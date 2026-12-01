import errno
import hashlib
import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple
from ..config import CHUNK_SIZE


# Windows 常见不可重试的致命磁盘/权限错误码
# 112 = ERROR_DISK_FULL, 39 = ERROR_HANDLE_DISK_FULL, 5 = ERROR_ACCESS_DENIED, 19 = ERROR_WRITE_PROTECT
NON_RETRYABLE_WINERRORS = {5, 19, 39, 112}
NON_RETRYABLE_ERRNOS = {errno.ENOSPC, errno.EACCES, errno.EPERM, errno.EROFS}


def is_disk_full_error(exc: BaseException) -> bool:
    winerr = getattr(exc, "winerror", None)
    err_no = getattr(exc, "errno", None)
    return err_no == errno.ENOSPC or winerr in (39, 112)


def is_non_retryable_io_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    winerr = getattr(exc, "winerror", None)
    err_no = getattr(exc, "errno", None)
    return (err_no in NON_RETRYABLE_ERRNOS) or (winerr in NON_RETRYABLE_WINERRORS)


def build_deterministic_temp_path(source_path: str, file_size: int, target_file: Path) -> Path:
    """
    基于完整源路径规范名 + 文件大小构造确定性临时文件名：
    1. 同目录下不同源文件（即使前 16 个字符完全相同，如运动相机连拍视频）拥有完全不同的 token，绝不串台；
    2. 同一源文件断网重试或重启软件续传时，自动命中同一临时文件，杜绝孤儿 .tmp 垃圾堆积。
    """
    norm_src = os.path.normcase(os.path.abspath(source_path))
    token = hashlib.blake2b(f"{norm_src}::{file_size}".encode("utf-8"), digest_size=6).hexdigest()
    safe_stem = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", target_file.stem)[:24] or "media"
    return target_file.parent / f".cam2nas.tmp.{safe_stem}.{token}"


def compute_file_hash(
    file_path: str,
    algorithm: str = "blake2b",
    progress_callback: Optional[Callable[[int], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None
) -> str:
    """
    计算完整文件哈希值（流式分块读取，防止大文件爆内存，支持毫秒级取消）。
    """
    hasher = hashlib.sha256() if algorithm == "sha256" else hashlib.blake2b()

    if not os.path.exists(file_path):
        raise FileNotFoundError(f"文件不存在: {file_path}")

    with open(file_path, "rb") as f:
        while True:
            if cancel_check and cancel_check():
                raise InterruptedError("用户手动中止了哈希计算")
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            if progress_callback:
                progress_callback(len(chunk))

    return hasher.hexdigest()


def compute_multipoint_fingerprint(
    file_path: str,
    cancel_check: Optional[Callable[[], bool]] = None
) -> Tuple[int, str]:
    """
    计算多点加密指纹（专为 NAS 网络超大视频优化）：
    包含：文件精确字节大小 + 头部 4MB + 内部均匀分布的 4 个采样段 (每段 2MB) + 尾部 4MB。
    返回: (文件大小, Blake2b 复合哈希)
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"文件不存在: {file_path}")

    size = os.path.getsize(file_path)
    hasher = hashlib.blake2b(digest_size=32)
    hasher.update(str(size).encode("utf-8"))

    sample_size = 2 * 1024 * 1024
    head_tail_size = 4 * 1024 * 1024

    if size <= 16 * 1024 * 1024:
        with open(file_path, "rb") as f:
            while True:
                if cancel_check and cancel_check():
                    raise InterruptedError("用户手动中止了指纹计算")
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return size, f"full_{hasher.hexdigest()}"

    with open(file_path, "rb") as f:
        if cancel_check and cancel_check():
            raise InterruptedError("用户手动中止了指纹计算")
        hasher.update(f.read(head_tail_size))

        for p in (0.2, 0.4, 0.6, 0.8):
            if cancel_check and cancel_check():
                raise InterruptedError("用户手动中止了指纹计算")
            f.seek(int(size * p))
            hasher.update(f.read(sample_size))

        if cancel_check and cancel_check():
            raise InterruptedError("用户手动中止了指纹计算")
        f.seek(max(0, size - head_tail_size))
        hasher.update(f.read(head_tail_size))

    return size, f"multi_{hasher.hexdigest()}"


def compute_quick_fingerprint(file_path: str) -> str:
    """
    计算快速首中尾指纹（用于扫描期免全盘读卡粗筛）：
    文件大小 + 前 64KB + 中间 64KB + 后 64KB 计算出的短指纹。
    """
    try:
        size = os.path.getsize(file_path)
    except OSError:
        return ""

    hasher = hashlib.blake2b(digest_size=16)
    hasher.update(str(size).encode("utf-8"))

    sample_size = 64 * 1024
    try:
        with open(file_path, "rb") as f:
            if size <= sample_size * 3:
                hasher.update(f.read())
            else:
                hasher.update(f.read(sample_size))
                f.seek(size // 2)
                hasher.update(f.read(sample_size))
                f.seek(max(0, size - sample_size))
                hasher.update(f.read(sample_size))
    except OSError:
        return ""

    return f"qfp_{hasher.hexdigest()}"


def validate_partial_file(source_path: str, temp_path: str, check_offset: int) -> bool:
    """
    断点续传前严密校验：确认已有部分数据是否与当前源文件严格一致。
    比对头段 256KB、中段 256KB 与安全断点前段 256KB。
    """
    if check_offset <= 0:
        return False
    try:
        check_slice = min(256 * 1024, check_offset)
        with open(source_path, "rb") as f_src, open(temp_path, "rb") as f_dst:
            # 1. 头部校验
            if f_src.read(check_slice) != f_dst.read(check_slice):
                return False
            # 2. 中间段校验
            if check_offset > check_slice * 4:
                mid_pos = (check_offset // 2) - (check_slice // 2)
                f_src.seek(mid_pos)
                f_dst.seek(mid_pos)
                if f_src.read(check_slice) != f_dst.read(check_slice):
                    return False
            # 3. 安全断点前尾部校验
            if check_offset > check_slice * 2:
                tail_pos = check_offset - check_slice
                f_src.seek(tail_pos)
                f_dst.seek(tail_pos)
                if f_src.read(check_slice) != f_dst.read(check_slice):
                    return False
        return True
    except Exception:
        return False


def feed_hasher_up_to_offset(
    file_path: str,
    offset: int,
    hasher,
    cancel_check: Optional[Callable[[], bool]] = None
) -> None:
    """
    在断点续传时，将源文件 0 到 offset 的数据读入 hasher，使其状态与断点精确对齐（支持取消）。
    """
    if offset <= 0:
        return
    remaining = offset
    with open(file_path, "rb") as f:
        while remaining > 0:
            if cancel_check and cancel_check():
                raise InterruptedError("用户手动中止了断点哈希预热")
            read_size = min(CHUNK_SIZE, remaining)
            chunk = f.read(read_size)
            if not chunk:
                break
            hasher.update(chunk)
            remaining -= len(chunk)


def stream_copy_resilient(
    source_path: str,
    temp_file: Path,
    file_size: int,
    compute_source_hash: bool = True,
    max_retries: int = 5,
    cancel_check: Optional[Callable[[], bool]] = None,
    on_chunk_copied: Optional[Callable[[int, float], None]] = None,
    on_retry: Optional[Callable[[int, int, str], None]] = None,
) -> Tuple[Optional[str], int, bool]:
    """
    工业级高可靠双缓冲断点续传流式拷贝引擎：
    - 独立预读线程 + 有界内存队列双缓冲，让“读源盘”与“写 NAS 网络”并行重叠，最大化吞吐率；
    - 采用 hasher.copy() 快照检查点机制：确保网络闪断重试时 src_hasher 与真实落盘字节 100% 严格同步，
      彻底杜绝重复 update 分块导致的源哈希污染 Bug；
    - 写入完毕强制 flush + os.fsync，确保数据真实落入远端存储而非停留于本机缓存；
    - 精准识别 ENOSPC (磁盘满) 与权限错误，立即终止无意义重试并清理残骸。

    返回: (computed_src_hash_or_none, newly_copied_or_resumed_bytes, was_cancelled)
    """
    resume_offset = 0
    if temp_file.exists():
        try:
            part_size = temp_file.stat().st_size
            if file_size > 16 * 1024 * 1024 and 4 * 1024 * 1024 < part_size < file_size:
                safe_check_offset = max(0, part_size - (4 * 1024 * 1024))
                if validate_partial_file(source_path, str(temp_file), safe_check_offset):
                    resume_offset = safe_check_offset
                    with open(temp_file, "r+b") as f_part:
                        f_part.truncate(resume_offset)
                else:
                    temp_file.unlink(missing_ok=True)
            else:
                temp_file.unlink(missing_ok=True)
        except OSError:
            pass

    src_hasher = hashlib.blake2b() if compute_source_hash else None
    if src_hasher and resume_offset > 0:
        feed_hasher_up_to_offset(source_path, resume_offset, src_hasher, cancel_check=cancel_check)

    if resume_offset > 0 and on_chunk_copied:
        on_chunk_copied(resume_offset, 0.0)

    # 已确认安全刷盘的检查点状态
    committed_offset = resume_offset
    committed_hasher = src_hasher.copy() if src_hasher else None

    retry_count = 0
    last_speed_ts = time.perf_counter()
    bytes_in_window = 0
    current_speed_mb = 0.0

    while True:
        if cancel_check and cancel_check():
            return None, committed_offset, True

        # 从最近一次已安全 flush 的检查点恢复，彻底防止重复累加哈希或空洞
        current_offset = committed_offset
        working_hasher = committed_hasher.copy() if committed_hasher else None
        unreported_delta = 0

        # 双缓冲预读队列 (最多缓冲 4 个 4MB 块 = 16MB 内存)
        buf_queue: "queue.Queue[object]" = queue.Queue(maxsize=4)
        stop_reader = threading.Event()
        reader_error: list = []
        EOF_SENTINEL = object()

        def _reader_worker(start_pos: int):
            try:
                with open(source_path, "rb") as f_src:
                    if start_pos > 0:
                        f_src.seek(start_pos)
                    while not stop_reader.is_set():
                        if cancel_check and cancel_check():
                            break
                        data = f_src.read(CHUNK_SIZE)
                        if not data:
                            break
                        while not stop_reader.is_set():
                            try:
                                buf_queue.put(data, timeout=0.2)
                                break
                            except queue.Full:
                                if cancel_check and cancel_check():
                                    return
            except BaseException as exc:
                reader_error.append(exc)
            finally:
                while not stop_reader.is_set():
                    try:
                        buf_queue.put(EOF_SENTINEL, timeout=0.2)
                        break
                    except queue.Full:
                        pass

        reader_thread = threading.Thread(target=_reader_worker, args=(current_offset,), daemon=True)
        reader_thread.start()

        try:
            open_mode = "r+b" if (temp_file.exists() and current_offset > 0) else "wb"
            with open(temp_file, open_mode) as f_dst:
                if current_offset > 0:
                    f_dst.seek(current_offset)
                    f_dst.truncate(current_offset)

                chunks_since_flush = 0
                cancelled = False

                while True:
                    if cancel_check and cancel_check():
                        cancelled = True
                        break

                    try:
                        item = buf_queue.get(timeout=0.3)
                    except queue.Empty:
                        if reader_error:
                            raise reader_error[0]
                        continue

                    if item is EOF_SENTINEL:
                        if reader_error:
                            raise reader_error[0]
                        break

                    chunk: bytes = item  # type: ignore
                    # 严格顺序：先写入目标文件，成功后再更新 working_hasher 与偏移
                    f_dst.write(chunk)
                    chunk_len = len(chunk)
                    if working_hasher is not None:
                        working_hasher.update(chunk)
                    current_offset += chunk_len
                    unreported_delta += chunk_len
                    bytes_in_window += chunk_len
                    chunks_since_flush += 1

                    # 每 4 个分块 (16MB) 刷新一次缓冲并推进检查点，兼顾高吞吐与断线零回退损耗
                    if chunks_since_flush >= 4:
                        f_dst.flush()
                        committed_offset = current_offset
                        if working_hasher is not None:
                            committed_hasher = working_hasher.copy()
                        chunks_since_flush = 0

                    now_ts = time.perf_counter()
                    dt = now_ts - last_speed_ts
                    if dt >= 0.4:
                        current_speed_mb = (bytes_in_window / (1024 * 1024)) / dt
                        last_speed_ts = now_ts
                        bytes_in_window = 0

                    if on_chunk_copied:
                        on_chunk_copied(chunk_len, current_speed_mb)
                        unreported_delta = 0

                if cancelled:
                    stop_reader.set()
                    reader_thread.join(timeout=2.0)
                    return None, current_offset, True

                # 完整写完：强制刷入操作系统及远端文件系统
                f_dst.flush()
                try:
                    os.fsync(f_dst.fileno())
                except OSError:
                    # 某些特殊虚拟文件系统不支持 fsync 可安全忽略，但标准磁盘/SMB 均支持
                    pass

                committed_offset = current_offset
                if working_hasher is not None:
                    committed_hasher = working_hasher.copy()

            stop_reader.set()
            reader_thread.join(timeout=2.0)
            final_hash = committed_hasher.hexdigest() if committed_hasher is not None else None
            return final_hash, committed_offset, False

        except (OSError, IOError, TimeoutError) as net_err:
            stop_reader.set()
            reader_thread.join(timeout=2.0)

            if cancel_check and cancel_check():
                return None, committed_offset, True

            # 若本轮有未提交到检查点却已上报给外部进度条的字节，回调负值修正进度防止超过 100%
            rollback_bytes = current_offset - committed_offset
            if rollback_bytes > 0 and on_chunk_copied:
                on_chunk_copied(-rollback_bytes, 0.0)

            # 磁盘空间不足或无权限：严禁无意义重试，清理半截残骸直接抛出明确错误
            if is_disk_full_error(net_err):
                try:
                    temp_file.unlink(missing_ok=True)
                except OSError:
                    pass
                raise IOError(f"目标存储空间不足，无法继续写入: {net_err}") from net_err

            if is_non_retryable_io_error(net_err):
                try:
                    temp_file.unlink(missing_ok=True)
                except OSError:
                    pass
                raise PermissionError(f"目标目录拒绝访问或文件受只读保护: {net_err}") from net_err

            retry_count += 1
            if retry_count > max_retries:
                # 保留已对齐到安全检查点的临时文件供后续恢复续传
                try:
                    if temp_file.exists() and committed_offset > 0:
                        with open(temp_file, "r+b") as f_trunc:
                            f_trunc.truncate(committed_offset)
                    elif temp_file.exists() and committed_offset == 0:
                        temp_file.unlink(missing_ok=True)
                except OSError:
                    pass
                raise IOError(
                    f"网络连接中断，已自动重试 {max_retries} 次仍未恢复 (已安全保留断点进度 {committed_offset // (1024 * 1024)} MB): {net_err}"
                ) from net_err

            wait_sec = min(2 * retry_count, 8)
            if on_retry:
                on_retry(retry_count, max_retries, str(net_err))
            time.sleep(wait_sec)
