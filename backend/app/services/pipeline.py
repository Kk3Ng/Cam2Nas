import os
import time
import uuid
from pathlib import Path
from datetime import datetime
from typing import Dict, Any, Optional, Callable, Set

from ..config import VERIFIED_STATUSES
from ..database import get_db
from .hasher import (
    compute_file_hash,
    compute_multipoint_fingerprint,
    build_deterministic_temp_path,
    stream_copy_resilient,
)


class IntakePipeline:
    def __init__(self, batch_id: str, cancel_check: Optional[Callable[[], bool]] = None):
        self.batch_id = batch_id
        self.cancel_check = cancel_check
        self.is_cancelled = False

    def execute(self, progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
        """
        执行高可靠双缓冲入库安全管道：
        1. 载入待处理批次项目，支持中断后精准续跑（校验 VERIFIED_STATUSES 且确认目标物理文件存在）。
        2. 双缓冲异步流式写入确定性临时文件，内置网络闪断自动重试与快照对齐哈希检查点。
        3. 后置独立完整性对账（小文件 100% 全量哈希，大文件多点加密指纹抽检，实事求是记录验证级别）。
        4. 原子落盘（同名防覆盖保留两份）并写入永久总账 Ledger。
        5. 结合失败项、排除项与源盘非媒体未知文件数，审慎给出报告结果。
        """
        with get_db() as conn:
            cursor = conn.cursor()
            batch_row = cursor.execute("SELECT * FROM batches WHERE id = ?", (self.batch_id,)).fetchone()
            if not batch_row:
                raise ValueError(f"Batch {self.batch_id} not found")

            batch_info = dict(batch_row)
            items = cursor.execute(
                "SELECT * FROM batch_items WHERE batch_id = ? ORDER BY id ASC",
                (self.batch_id,)
            ).fetchall()

            cursor.execute("UPDATE batches SET status = 'IN_PROGRESS' WHERE id = ?", (self.batch_id,))

        items_dict = [dict(row) for row in items]
        total_items = len(items_dict)
        unrecognized_count = int(batch_info.get("unrecognized_count") or 0)

        # 精确计算需要实际拷贝或续跑核验的总字节数作为进度分母
        expected_copy_bytes = sum(
            int(it.get("file_size") or 0)
            for it in items_dict
            if it.get("action") in ("COPY", "RESOLVE_CONFLICT")
        )

        copied_bytes = 0
        success_count = 0
        fail_count = 0
        skip_count = 0
        error_summary_list = []
        created_dirs: Set[str] = set()
        LARGE_FILE_THRESHOLD = 64 * 1024 * 1024  # 64MB

        with get_db() as conn:
            for idx, item in enumerate(items_dict):
                if self.cancel_check and self.cancel_check():
                    self.is_cancelled = True
                    break

                item_id = item["id"]
                action = item["action"]
                source_path = item["source_path"]
                target_path = item["target_path"]
                file_size = int(item.get("file_size") or 0)
                file_name = item.get("file_name") or Path(source_path).name
                source_hash = item.get("source_hash") or item.get("file_hash")

                # 1. 断点续跑恢复：必须处于权威已验证状态且 NAS 物理目标文件真实存在，方可无缝跳过
                if item.get("status") in VERIFIED_STATUSES and target_path and os.path.exists(target_path):
                    success_count += 1
                    copied_bytes += file_size
                    continue

                # 2. 原本即为跳过重复或用户手动排除项
                if action in ("SKIP_DUPLICATE", "EXCLUDED"):
                    skip_count += 1
                    if item.get("status") != "SKIPPED":
                        conn.execute("UPDATE batch_items SET status = 'SKIPPED' WHERE id = ?", (item_id,))
                        conn.commit()
                    continue

                # 3. 扫描阶段已标记为不可读/错误的项
                if action == "ERROR":
                    fail_count += 1
                    err_txt = item.get("error_message") or "扫描预检异常"
                    error_summary_list.append(f"[{file_name}] {err_txt}")
                    if item.get("status") != "FAILED":
                        conn.execute(
                            "UPDATE batch_items SET status = 'FAILED', error_message = ? WHERE id = ?",
                            (err_txt, item_id)
                        )
                        conn.commit()
                    continue

                target_file = Path(target_path)
                temp_file = build_deterministic_temp_path(source_path, file_size, target_file)

                try:
                    parent_str = str(target_file.parent)
                    if parent_str not in created_dirs:
                        target_file.parent.mkdir(parents=True, exist_ok=True)
                        created_dirs.add(parent_str)

                    conn.execute("UPDATE batch_items SET status = 'COPYING' WHERE id = ?", (item_id,))
                    conn.commit()

                    if not os.path.exists(source_path):
                        raise FileNotFoundError(f"源文件丢失或无法读取: {source_path}")

                    src_stat = os.stat(source_path)

                    def _on_chunk(delta_bytes: int, speed_mb: float):
                        nonlocal copied_bytes
                        copied_bytes = max(0, copied_bytes + delta_bytes)
                        if progress_callback:
                            progress_callback({
                                "batch_id": self.batch_id,
                                "phase": "COPYING",
                                "current_index": idx + 1,
                                "total_files": total_items,
                                "current_file": file_name,
                                "copied_bytes": copied_bytes,
                                "total_bytes": expected_copy_bytes,
                                "speed_mb": round(speed_mb, 2),
                                "success_count": success_count,
                                "fail_count": fail_count,
                                "skip_count": skip_count
                            })

                    def _on_retry(attempt: int, max_attempts: int, err_detail: str):
                        if progress_callback:
                            progress_callback({
                                "batch_id": self.batch_id,
                                "phase": "COPYING",
                                "current_index": idx + 1,
                                "total_files": total_items,
                                "current_file": f"{file_name} (网络重试 {attempt}/{max_attempts}...)",
                                "copied_bytes": copied_bytes,
                                "total_bytes": expected_copy_bytes,
                                "speed_mb": 0.0,
                                "success_count": success_count,
                                "fail_count": fail_count,
                                "skip_count": skip_count
                            })

                    computed_src_hash, _, was_cancelled = stream_copy_resilient(
                        source_path=source_path,
                        temp_file=temp_file,
                        file_size=file_size,
                        compute_source_hash=True,  # 入库需记录真实全量 file_hash 至永久总账 Ledger
                        max_retries=5,
                        cancel_check=self.cancel_check,
                        on_chunk_copied=_on_chunk,
                        on_retry=_on_retry,
                    )

                    if was_cancelled:
                        self.is_cancelled = True
                        # 若为大文件且已有超过 8MB 进度，保留确定性临时切片以便下次断点续传；小文件直接清理
                        if file_size <= 16 * 1024 * 1024 and temp_file.exists():
                            try:
                                temp_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                        conn.execute(
                            "UPDATE batch_items SET status = 'PENDING', updated_at = ? WHERE id = ?",
                            (datetime.now().isoformat(), item_id)
                        )
                        conn.commit()
                        break

                    # 校验扫描期源哈希与读取期源哈希一致性
                    if source_hash and not str(source_hash).startswith("qfp_"):
                        if computed_src_hash != source_hash:
                            try:
                                temp_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                            raise IOError(
                                f"源文件读取期间内容变更或完整性校验失败! 期望 {source_hash[:12]}... vs 实际 {str(computed_src_hash)[:12]}..."
                            )
                    else:
                        source_hash = computed_src_hash

                    # 后置完整性对账校验
                    conn.execute(
                        "UPDATE batch_items SET status = 'VERIFYING', source_hash = ? WHERE id = ?",
                        (source_hash, item_id)
                    )
                    conn.commit()

                    if progress_callback:
                        progress_callback({
                            "batch_id": self.batch_id,
                            "phase": "VERIFYING",
                            "current_index": idx + 1,
                            "total_files": total_items,
                            "current_file": file_name,
                            "copied_bytes": copied_bytes,
                            "total_bytes": expected_copy_bytes,
                            "speed_mb": 0.0,
                            "success_count": success_count,
                            "fail_count": fail_count,
                            "skip_count": skip_count
                        })

                    if not temp_file.exists():
                        raise FileNotFoundError(f"目标临时文件丢失: {temp_file}")

                    target_stat = temp_file.stat()
                    if target_stat.st_size != file_size:
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise IOError(f"目标文件大小不匹配! 期望 {file_size} 字节 vs 实际写入 {target_stat.st_size} 字节")

                    if file_size > LARGE_FILE_THRESHOLD:
                        _, src_fp = compute_multipoint_fingerprint(source_path, cancel_check=self.cancel_check)
                        _, dst_fp = compute_multipoint_fingerprint(str(temp_file), cancel_check=self.cancel_check)
                        if src_fp != dst_fp:
                            try:
                                temp_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                            raise IOError(f"目标文件多点加密抽检不匹配! 源指纹: {src_fp[:16]} vs 目标指纹: {dst_fp[:16]}")
                        target_computed_hash = f"fp:{dst_fp}"
                        verify_status = "VERIFIED_SAMPLE"
                    else:
                        target_computed_hash = compute_file_hash(str(temp_file), cancel_check=self.cancel_check)
                        if target_computed_hash != source_hash:
                            try:
                                temp_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                            raise IOError(f"目标文件全量哈希校验失败! 源哈希: {str(source_hash)[:16]} vs 目标哈希: {target_computed_hash[:16]}")
                        verify_status = "VERIFIED_FULL_HASH"

                    if self.cancel_check and self.cancel_check():
                        self.is_cancelled = True
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        break

                    # 原子重命名落地（同名冲突时保留两份，绝不删旧文件或静默覆盖）
                    final_target = target_file
                    if final_target.exists():
                        safe_stem = final_target.stem
                        safe_ext = final_target.suffix
                        final_target = final_target.parent / f"{safe_stem}_collision_{uuid.uuid4().hex[:6]}{safe_ext}"

                    temp_file.rename(final_target)

                    try:
                        os.utime(final_target, (src_stat.st_atime, src_stat.st_mtime))
                    except Exception:
                        pass

                    now_str = datetime.now().isoformat()
                    final_target_str = os.path.abspath(str(final_target))

                    conn.execute("""
                        UPDATE batch_items
                        SET status = ?,
                            target_hash = ?,
                            target_path = ?,
                            updated_at = ?
                        WHERE id = ?
                    """, (verify_status, target_computed_hash, final_target_str, now_str, item_id))

                    conn.execute("""
                        INSERT OR REPLACE INTO ledger (
                            file_hash, file_size, original_name, file_ext,
                            camera_make, camera_model, shot_time,
                            source_path, target_path, imported_at,
                            batch_id, verify_status, verify_time
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        source_hash,
                        file_size,
                        file_name,
                        item.get("file_ext") or Path(source_path).suffix.lower(),
                        item.get("camera_make"),
                        item.get("camera_model"),
                        item.get("shot_time"),
                        source_path,
                        final_target_str,
                        now_str,
                        self.batch_id,
                        verify_status,
                        now_str
                    ))
                    conn.commit()
                    success_count += 1

                except InterruptedError:
                    self.is_cancelled = True
                    if file_size <= 16 * 1024 * 1024 and temp_file.exists():
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                    conn.execute("""
                        UPDATE batch_items
                        SET status = 'PENDING',
                            error_message = '用户手动暂停/中止入库',
                            updated_at = ?
                        WHERE id = ?
                    """, (datetime.now().isoformat(), item_id))
                    conn.commit()
                    break
                except Exception as e:
                    err_msg = str(e)
                    if "已安全保留断点进度" not in err_msg and temp_file.exists():
                        try:
                            temp_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                    fail_count += 1
                    error_summary_list.append(f"[{file_name}] {err_msg}")

                    conn.execute("""
                        UPDATE batch_items
                        SET status = 'FAILED',
                            error_message = ?,
                            updated_at = ?
                        WHERE id = ?
                    """, (err_msg, datetime.now().isoformat(), item_id))
                    conn.commit()

            # 批次总结与审慎安全核验裁决
            excluded_count = sum(1 for it in items_dict if it.get("action") == "EXCLUDED")
            final_status = "COMPLETED"
            safe_to_format = 0

            if self.is_cancelled:
                final_status = "INTERRUPTED"
                error_summary_list.append("[提示] 入库任务已中止，已保留已完成记录与大文件断点，严禁清理原存储卡！")
            elif fail_count > 0:
                final_status = "FAILED" if success_count == 0 else "PARTIAL_FAILURE"
                error_summary_list.append(f"[警告] 本批次存在 {fail_count} 个文件处理失败，严禁清理原存储卡！")
            elif excluded_count > 0:
                final_status = "COMPLETED"
                error_summary_list.append(f"[提示] 您手动排除了 {excluded_count} 个文件未导入 NAS，原卡中仍有未备份文件！")
            elif unrecognized_count > 0:
                final_status = "COMPLETED"
                error_summary_list.append(
                    f"[提示] 源盘内存在 {unrecognized_count} 个非相机媒体格式文件未纳入本次入库（可使用「文件直传」处理），请核实后再操作原盘！"
                )
            else:
                safe_to_format = 1 if (success_count > 0 or skip_count > 0) else 0

            now_str = datetime.now().isoformat()
            err_summary = "\n".join(error_summary_list) if error_summary_list else None

            conn.execute("""
                UPDATE batches
                SET status = ?,
                    safe_to_format = ?,
                    success_count = ?,
                    fail_count = ?,
                    skip_count = ?,
                    excluded_count = ?,
                    copied_bytes = ?,
                    error_summary = ?,
                    completed_at = ?
                WHERE id = ?
            """, (
                final_status,
                safe_to_format,
                success_count,
                fail_count,
                skip_count,
                excluded_count,
                copied_bytes,
                err_summary,
                now_str,
                self.batch_id
            ))
            conn.commit()

        result = {
            "batch_id": self.batch_id,
            "status": final_status,
            "safe_to_format": bool(safe_to_format),
            "total_files": total_items,
            "success_count": success_count,
            "fail_count": fail_count,
            "skip_count": skip_count,
            "excluded_count": excluded_count,
            "unrecognized_count": unrecognized_count,
            "copied_bytes": copied_bytes,
            "errors": error_summary_list,
            "completed_at": now_str
        }

        if progress_callback:
            progress_callback({
                "batch_id": self.batch_id,
                "phase": "FINISHED",
                "final_result": result
            })

        return result
