import io
import json
import os
import re
import shutil
import hashlib
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Set

import cv2
import numpy as np
from PIL import Image, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

from ..config import APP_DIR, ALL_SUPPORTED_EXTENSIONS, IMAGE_EXTENSIONS, RAW_EXTENSIONS, THUMB_CACHE_DIR
from .hasher import compute_file_hash
from .metadata_service import extract_exif_data

# 合理放宽上限至 2.5 亿像素（支持亿级像素中画幅与正常全景拼接，同时防范恶意畸形解压炸弹导致 OOM）
Image.MAX_IMAGE_PIXELS = 250_000_000

QUARANTINE_DIR_NAME = "重复隔离区"
DEDUP_CACHE_DIR = APP_DIR / "dedup_cache"
DEDUP_CACHE_FILE = DEDUP_CACHE_DIR / "latest_dedup_result.json"

# 预计算 8-bit 字节置位查找表 (用于 NumPy 极速向量化汉明距离计算)
_POPCOUNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)

# 精准识别副本后缀特征（彻底修复旧版把 IMG_2024... / IMG_1001 误判为副本的 Bug）
_DIRTY_COPY_STEM_RE = re.compile(
    r"(?:_collision_[0-9a-f]{4,}|_conflict_[0-9a-f]{4,}|\(\d+\)|_copy\d*|\s-\s副本.*|\s副本\d*|_[1-9])$",
    re.IGNORECASE,
)

_dedup_run_lock = threading.Lock()
_dedup_cancel_event = threading.Event()


def request_cancel_dedup() -> None:
    """请求安全中止正在运行的查重扫描"""
    _dedup_cancel_event.set()


def save_dedup_cache(result: Dict[str, Any]) -> str:
    """原子持久化保存最新一次查重排查结果报告至本地缓存"""
    try:
        DEDUP_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        cache_data = {
            "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "result": result
        }
        tmp_file = DEDUP_CACHE_FILE.with_suffix(".json.tmp")
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(cache_data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, DEDUP_CACHE_FILE)
        return str(DEDUP_CACHE_FILE)
    except Exception:
        return ""


def get_dedup_cache_summary() -> Dict[str, Any]:
    """获取本地排查缓存的摘要信息"""
    if not DEDUP_CACHE_FILE.exists():
        return {"has_cache": False}
    try:
        with open(DEDUP_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        res = data.get("result", {})
        return {
            "has_cache": True,
            "saved_at": data.get("saved_at", ""),
            "mode": res.get("mode", "EXACT"),
            "target_dirs": res.get("target_dirs", []),
            "total_scanned_files": res.get("total_scanned_files", 0),
            "duplicate_groups_count": res.get("duplicate_groups_count", 0),
            "total_redundant_files": res.get("total_redundant_files", 0),
            "total_redundant_bytes": res.get("total_redundant_bytes", 0),
            "stats": res.get("stats", {})
        }
    except Exception:
        return {"has_cache": False}


def load_dedup_cache() -> Optional[Dict[str, Any]]:
    """完整载入本地排查缓存结果"""
    if not DEDUP_CACHE_FILE.exists():
        return None
    try:
        with open(DEDUP_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("result")
    except Exception:
        return None


def clear_dedup_cache() -> bool:
    """清理历史排查缓存"""
    try:
        if DEDUP_CACHE_FILE.exists():
            DEDUP_CACHE_FILE.unlink()
        return True
    except Exception:
        return False


_dedup_progress: Dict[str, Any] = {
    "is_running": False,
    "phase": "IDLE",  # IDLE, SCANNING, PARTIAL_HASH, FULL_HASH, PHASH, CLUSTERING, DONE, CANCELLED, ERROR
    "message": "空闲",
    "total_files": 0,
    "current_file": "",
    "percent": 0
}


def is_dedup_running() -> bool:
    return bool(_dedup_progress.get("is_running", False))


def get_dedup_progress() -> Dict[str, Any]:
    return dict(_dedup_progress)


def update_dedup_progress(
    phase: str,
    message: str,
    total_files: int = 0,
    current_file: str = "",
    percent: int = 0
):
    _dedup_progress["is_running"] = (phase not in ("IDLE", "DONE", "ERROR", "CANCELLED"))
    _dedup_progress["phase"] = phase
    _dedup_progress["message"] = message
    if total_files > 0:
        _dedup_progress["total_files"] = total_files
    if current_file:
        _dedup_progress["current_file"] = current_file
    if percent >= 0:
        _dedup_progress["percent"] = min(100, percent)


def fast_scandir_files(root: Path, quarantine_dir_name: str, scan_all_files: bool = True):
    """
    针对 Windows SMB / NAS 优化的极速目录遍历器：
    一次拉取 WIN32_FIND_DATA 并将 (Path, size, mtime, name, ext) 全链路透传，杜绝后续重复远程 stat/resolve。
    """
    subdirs = [str(root)]
    ignored_sys = {"$recycle.bin", "system volume information", ".trashes", ".spotlight-v100"}
    while subdirs:
        if _dedup_cancel_event.is_set():
            raise InterruptedError("用户手动中止了查重扫描")
        curr = subdirs.pop()
        try:
            with os.scandir(curr) as it:
                for entry in it:
                    try:
                        name = entry.name
                        if name.startswith("._") or name in ("Thumbs.db", "desktop.ini", ".DS_Store"):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if name != quarantine_dir_name and name.lower() not in ignored_sys:
                                subdirs.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(name)[1].lower()
                            if scan_all_files or ext in ALL_SUPPORTED_EXTENSIONS:
                                st = entry.stat(follow_symlinks=False)
                                if st.st_size > 0:
                                    yield Path(entry.path), st.st_size, st.st_mtime, name, ext
                    except OSError:
                        continue
        except OSError:
            continue


def compute_partial_hash(file_path: str, file_size: Optional[int] = None, chunk_size: int = 8192) -> str:
    """三阶稀疏指纹（首中尾各 8KB，复用已知 file_size 省去一次远程 getsize）"""
    hasher = hashlib.blake2b(digest_size=16)
    size = file_size if file_size is not None else os.path.getsize(file_path)
    with open(file_path, "rb") as f:
        if size <= chunk_size * 3:
            hasher.update(f.read())
        else:
            hasher.update(f.read(chunk_size))
            f.seek(size // 2)
            hasher.update(f.read(chunk_size))
            f.seek(size - chunk_size)
            hasher.update(f.read(chunk_size))
    return hasher.hexdigest()


def _extract_embedded_jpeg_from_raw(file_path: str, max_scan_bytes: int = 24 * 1024 * 1024) -> Optional[bytes]:
    """
    轻量级无依赖 RAW 内嵌预览图提取器：
    主流相机 RAW (.CR2, .CR3, .ARW, .NEF, .DNG, .RAF, .ORF, .RW2) 均在头部/前段内嵌全尺寸或高分 JPEG 预览。
    通过定位最大有效 JPEG SOI (FF D8 FF) ~ EOI (FF D9) 数据段，毫秒级解码 RAW 预览而无需安装重型 rawpy。
    """
    try:
        with open(file_path, "rb") as f:
            buf = f.read(max_scan_bytes)

        best_jpeg: Optional[bytes] = None
        search_pos = 0
        # 寻找头部包含 JFIF / Exif 标记的合法 JPEG 段，取体积最大的一段（避免取到 160x120 微缩图标）
        while True:
            soi = buf.find(b"\xff\xd8\xff", search_pos)
            if soi == -1:
                break
            # 验证第 4 字节为常见 JPEG 标记 (E0/E1/DB/C0/C4/EE)
            if soi + 4 < len(buf) and buf[soi + 3] in (0xE0, 0xE1, 0xDB, 0xC0, 0xC4, 0xEE):
                # 从该 SOI 向后找对应的 EOI，处理可能嵌套的小 EXIF 缩略图
                eoi_search = soi + 4096
                while True:
                    eoi = buf.find(b"\xff\xd9", eoi_search)
                    if eoi == -1:
                        break
                    cand = buf[soi: eoi + 2]
                    # 校验能否被 PIL 识别且宽度 >= 320px
                    if len(cand) > 16384 and (best_jpeg is None or len(cand) > len(best_jpeg)):
                        try:
                            with Image.open(io.BytesIO(cand)) as test_im:
                                if test_im.width >= 320 and test_im.height >= 240:
                                    best_jpeg = cand
                                    break
                        except Exception:
                            pass
                    eoi_search = eoi + 2
                    if eoi_search - soi > 16 * 1024 * 1024:
                        break
            search_pos = soi + 3
        return best_jpeg
    except Exception:
        return None


def _open_image_or_raw(file_path: str) -> Optional[Image.Image]:
    """统一打开常规图片或相机 RAW 内嵌预览图（自动应用 EXIF 方向校正）"""
    ext = os.path.splitext(file_path)[1].lower()
    if ext in RAW_EXTENSIONS:
        jpeg_bytes = _extract_embedded_jpeg_from_raw(file_path)
        if jpeg_bytes:
            img = Image.open(io.BytesIO(jpeg_bytes))
            return ImageOps.exif_transpose(img)
    img = Image.open(file_path)
    return ImageOps.exif_transpose(img)


def compute_phash_from_pil(img: Image.Image) -> int:
    """从已打开并校正方向的 PIL Image 计算 64 位 DCT 感知哈希"""
    img_gray = img.convert("L").resize((32, 32), Image.Resampling.BILINEAR)
    arr = np.array(img_gray, dtype=np.float32)
    dct = cv2.dct(arr)
    dct_low = dct[:8, :8]
    med = float(np.median(dct_low[1:, 1:]))
    bits = (dct_low > med).flatten()
    # 使用位运算组装 64-bit 无符号整数
    h = 0
    for b in bits:
        h = (h << 1) | int(b)
    return h


def compute_phash(image_path: str) -> Optional[int]:
    """独立计算单张图像 64 位感知哈希（兼容外部调用）"""
    try:
        img = _open_image_or_raw(image_path)
        if img is None:
            return None
        with img:
            return compute_phash_from_pil(img)
    except Exception:
        return None


def get_file_quick_info(
    p: Path,
    base_meta: Optional[Dict[str, Any]] = None,
    pre_size: Optional[int] = None,
    pre_mtime: Optional[float] = None,
) -> Dict[str, Any]:
    """
    获取单个媒体文件的关键对比属性，最大限度复用已知 size/mtime 减少 SMB 网络 I/O。
    """
    abs_path = os.path.abspath(str(p))
    if pre_size is None or pre_mtime is None:
        try:
            st = p.stat()
            size = st.st_size
            mtime_val = st.st_mtime
        except OSError:
            size = 0
            mtime_val = 0.0
    else:
        size = pre_size
        mtime_val = pre_mtime

    mtime_str = datetime.fromtimestamp(mtime_val).strftime("%Y-%m-%d %H:%M:%S") if mtime_val > 0 else ""
    ext = p.suffix.lower()

    if base_meta is not None:
        return {
            "file_name": p.name,
            "name": p.name,
            "path": abs_path,
            "file_size": size,
            "size": size,
            "width": base_meta.get("width", 0),
            "height": base_meta.get("height", 0),
            "resolution": base_meta.get("resolution", 0),
            "mtime": mtime_str,
            "shot_time": base_meta.get("shot_time"),
            "is_raw": base_meta.get("is_raw", ext in RAW_EXTENSIONS)
        }

    width = 0
    height = 0
    shot_time = None

    if ext in IMAGE_EXTENSIONS or ext in RAW_EXTENSIONS:
        try:
            img = _open_image_or_raw(abs_path)
            if img is not None:
                with img:
                    width, height = img.size
                    exif = img.getexif()
                    if exif:
                        exif_sub = {}
                        try:
                            exif_sub = exif.get_ifd(0x8769) or {}
                        except Exception:
                            pass
                        for tag_id in (36867, 36868, 306):
                            val = exif_sub.get(tag_id) or exif.get(tag_id)
                            if val:
                                try:
                                    shot_time = datetime.strptime(str(val).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
                                    break
                                except ValueError:
                                    pass
        except Exception:
            pass

        if not shot_time and ext in RAW_EXTENSIONS:
            try:
                exif_info = extract_exif_data(abs_path)
                if exif_info.get("shot_time"):
                    shot_time = exif_info["shot_time"].strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                pass

    return {
        "file_name": p.name,
        "name": p.name,
        "path": abs_path,
        "file_size": size,
        "size": size,
        "width": width,
        "height": height,
        "resolution": width * height,
        "mtime": mtime_str,
        "shot_time": shot_time,
        "is_raw": ext in RAW_EXTENSIONS
    }


def normalize_target_dirs(target_dirs: Any) -> List[Path]:
    """统一规整化输入目录为 Path 列表并校验存在性"""
    if isinstance(target_dirs, (str, Path)):
        dirs = [target_dirs]
    elif isinstance(target_dirs, (list, set, tuple)):
        dirs = list(target_dirs)
    else:
        dirs = []

    valid_paths: List[Path] = []
    seen = set()
    for d in dirs:
        if not d or not str(d).strip():
            continue
        p = Path(str(d).strip())
        abs_s = os.path.normcase(os.path.abspath(str(p)))
        if p.exists() and p.is_dir() and abs_s not in seen:
            valid_paths.append(Path(os.path.abspath(str(p))))
            seen.add(abs_s)

    if not valid_paths:
        raise ValueError(f"指定的比对目录均不存在或无法访问: {target_dirs}")
    return valid_paths


def _is_clean_original_name(filename: str) -> int:
    """判断文件名是否为未经冲突后缀污染的干净原名 (1=干净优先保留, 0=疑似副本)"""
    stem = os.path.splitext(filename)[0]
    return 0 if _DIRTY_COPY_STEM_RE.search(stem) else 1


def scan_exact_duplicates(target_dirs: Any, scan_all_files: bool = True, progress_callback=None) -> Dict[str, Any]:
    """
    模式 1：字节级 100% 精确查重（三层漏斗 + 多线程并发加速 + 毫秒级响应取消）
    """
    if not _dedup_run_lock.acquire(blocking=False):
        raise RuntimeError("已有查重巡检任务正在后台运行中，请等待完成或先中止当前任务")

    _dedup_cancel_event.clear()
    try:
        valid_roots = normalize_target_dirs(target_dirs)
        primary_root = valid_roots[0]

        update_dedup_progress("SCANNING", "正在极速遍历目录结构与文件尺寸...", percent=5)

        size_groups: Dict[int, List[Tuple[Path, int, float]]] = defaultdict(list)
        total_scanned = 0
        scanned_paths: Set[str] = set()

        for root in valid_roots:
            for p, sz, mtime, name, ext in fast_scandir_files(root, QUARANTINE_DIR_NAME, scan_all_files=scan_all_files):
                p_str = os.path.normcase(os.path.abspath(str(p)))
                if p_str in scanned_paths:
                    continue
                scanned_paths.add(p_str)
                total_scanned += 1
                size_groups[sz].append((p, sz, mtime))
                if total_scanned % 500 == 0:
                    update_dedup_progress("SCANNING", f"已快速索引 {total_scanned} 个文件...", total_files=total_scanned, percent=10)

        candidate_entries: List[Tuple[Path, int, float]] = []
        for sz, items in size_groups.items():
            if len(items) >= 2:
                candidate_entries.extend(items)
        total_cand_files = len(candidate_entries)

        update_dedup_progress(
            "PARTIAL_HASH",
            f"正在并发计算首中尾稀疏指纹 (共 {total_cand_files} 个同尺寸候选文件)...",
            total_files=total_scanned,
            percent=25
        )

        # 第 2 层：多线程并发计算首中尾稀疏指纹
        partial_groups: Dict[Tuple[int, str], List[Tuple[Path, int, float]]] = defaultdict(list)
        max_workers = min(8, max(2, os.cpu_count() or 4))

        if total_cand_files > 0:
            done_cnt = 0

            def _partial_task(entry: Tuple[Path, int, float]):
                if _dedup_cancel_event.is_set():
                    raise InterruptedError("用户手动中止了查重扫描")
                p_obj, f_sz, f_mt = entry
                ph = compute_partial_hash(str(p_obj), file_size=f_sz)
                return (f_sz, ph, entry)

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = [pool.submit(_partial_task, ent) for ent in candidate_entries]
                for fut in as_completed(futs):
                    if _dedup_cancel_event.is_set():
                        raise InterruptedError("用户手动中止了查重扫描")
                    done_cnt += 1
                    try:
                        f_sz, ph, ent = fut.result()
                        partial_groups[(f_sz, ph)].append(ent)
                    except InterruptedError:
                        raise
                    except Exception:
                        continue
                    if done_cnt % 50 == 0 or done_cnt == total_cand_files:
                        pct = 25 + int((done_cnt / max(1, total_cand_files)) * 25)
                        update_dedup_progress(
                            "PARTIAL_HASH",
                            f"稀疏指纹初筛 ({done_cnt}/{total_cand_files})...",
                            total_files=total_scanned,
                            percent=pct
                        )

        candidate_partial_groups = [entries for _, entries in partial_groups.items() if len(entries) >= 2]
        total_full_cand = sum(len(entries) for entries in candidate_partial_groups)

        update_dedup_progress(
            "FULL_HASH",
            f"正在执行最终全量 BLAKE2b 对账 (共 {len(candidate_partial_groups)} 组疑似重复)...",
            total_files=total_scanned,
            percent=50
        )

        # 第 3 层：全量哈希确认
        full_groups: Dict[str, List[Tuple[Path, int, float]]] = defaultdict(list)
        processed_full = 0
        cancel_fn = _dedup_cancel_event.is_set

        for entries in candidate_partial_groups:
            for p_obj, f_sz, f_mt in entries:
                if cancel_fn():
                    raise InterruptedError("用户手动中止了查重扫描")
                processed_full += 1
                fname = p_obj.name
                pct = 50 + int((processed_full / max(1, total_full_cand)) * 42)
                update_dedup_progress(
                    "FULL_HASH",
                    f"最终哈希核验 ({processed_full}/{total_full_cand}): {fname}",
                    current_file=fname,
                    total_files=total_scanned,
                    percent=pct
                )
                try:
                    if f_sz > 32 * 1024 * 1024:
                        hashed_bytes = 0
                        last_update = time.perf_counter()

                        def _on_chunk(chunk_len: int):
                            nonlocal hashed_bytes, last_update
                            hashed_bytes += chunk_len
                            now = time.perf_counter()
                            if now - last_update > 0.4:
                                last_update = now
                                mb_done = hashed_bytes / (1024 * 1024)
                                mb_total = f_sz / (1024 * 1024)
                                update_dedup_progress(
                                    "FULL_HASH",
                                    f"大文件对账 ({processed_full}/{total_full_cand}): {fname} ({mb_done:.0f}/{mb_total:.0f} MB)",
                                    current_file=fname,
                                    total_files=total_scanned,
                                    percent=pct
                                )

                        f_hash = compute_file_hash(str(p_obj), progress_callback=_on_chunk, cancel_check=cancel_fn)
                    else:
                        f_hash = compute_file_hash(str(p_obj), cancel_check=cancel_fn)
                    full_groups[f_hash].append((p_obj, f_sz, f_mt))
                except InterruptedError:
                    raise
                except Exception:
                    continue

        duplicate_groups = []
        total_duplicate_files = 0
        total_redundant_bytes = 0

        for f_hash, entries in full_groups.items():
            if len(entries) >= 2:
                p0, sz0, mt0 = entries[0]
                primary_info = get_file_quick_info(p0, pre_size=sz0, pre_mtime=mt0)
                items_info = [primary_info]
                for p_i, sz_i, mt_i in entries[1:]:
                    items_info.append(get_file_quick_info(p_i, base_meta=primary_info, pre_size=sz_i, pre_mtime=mt_i))

                def rank_key(item: Dict[str, Any]):
                    has_shot = 1 if item["shot_time"] else 0
                    is_clean = _is_clean_original_name(item["file_name"])
                    path_depth = -len(Path(item["path"]).parts)
                    return (is_clean, has_shot, path_depth)

                sorted_items = sorted(items_info, key=rank_key, reverse=True)
                group_items = []
                for idx, item in enumerate(sorted_items):
                    is_keep = (idx == 0)
                    item["recommendation"] = "KEEP" if is_keep else "QUARANTINE"
                    item["is_primary"] = is_keep
                    group_items.append(item)
                    if not is_keep:
                        total_duplicate_files += 1
                        total_redundant_bytes += item["file_size"]

                group_redundant_bytes = sum(it["file_size"] for it in group_items if it["recommendation"] == "QUARANTINE")
                duplicate_groups.append({
                    "group_id": f_hash[:12],
                    "type": "EXACT",
                    "similarity_score": 100,
                    "file_size": sorted_items[0]["file_size"],
                    "potential_freed_bytes": group_redundant_bytes,
                    "primary_file": sorted_items[0]["path"],
                    "items": group_items
                })

        stats = {
            "total_scanned": total_scanned,
            "groups_count": len(duplicate_groups),
            "redundant_count": total_duplicate_files,
            "potential_freed_bytes": total_redundant_bytes,
        }

        update_dedup_progress(
            "DONE",
            f"查重完成！共扫描 {total_scanned} 个文件，发现 {len(duplicate_groups)} 组重复",
            total_files=total_scanned,
            percent=100
        )

        result_payload = {
            "mode": "EXACT",
            "target_dir": str(primary_root),
            "target_dirs": [str(r) for r in valid_roots],
            "total_scanned_files": total_scanned,
            "duplicate_groups_count": len(duplicate_groups),
            "total_redundant_files": total_duplicate_files,
            "total_redundant_bytes": total_redundant_bytes,
            "stats": stats,
            "groups": duplicate_groups
        }
        save_dedup_cache(result_payload)
        return result_payload

    except InterruptedError as ie:
        update_dedup_progress("CANCELLED", str(ie))
        raise
    except Exception as e:
        update_dedup_progress("ERROR", f"查重异常中断: {str(e)}")
        raise
    finally:
        _dedup_run_lock.release()


def scan_similar_duplicates(target_dirs: Any, threshold: int = 4, progress_callback=None) -> Dict[str, Any]:
    """
    模式 2：精准视觉感知相似查重 (pHash + DCT + 多线程单次解码 + NumPy 向量化聚类)
    """
    if not _dedup_run_lock.acquire(blocking=False):
        raise RuntimeError("已有查重巡检任务正在后台运行中，请等待完成或先中止当前任务")

    _dedup_cancel_event.clear()
    try:
        valid_roots = normalize_target_dirs(target_dirs)
        primary_root = valid_roots[0]

        update_dedup_progress("SCANNING", "正在极速扫描目录中的图片与相机 RAW 文件...", percent=5)

        candidates: List[Tuple[Path, int, float]] = []
        scanned_paths: Set[str] = set()

        for root in valid_roots:
            for p, sz, mtime, name, ext in fast_scandir_files(root, QUARANTINE_DIR_NAME, scan_all_files=False):
                if ext in IMAGE_EXTENSIONS or ext in RAW_EXTENSIONS:
                    p_str = os.path.normcase(os.path.abspath(str(p)))
                    if p_str in scanned_paths:
                        continue
                    scanned_paths.add(p_str)
                    candidates.append((p, sz, mtime))
                    if len(candidates) % 500 == 0:
                        update_dedup_progress("SCANNING", f"已发现 {len(candidates)} 张图片/RAW...", percent=10)

        total_scanned = len(candidates)
        update_dedup_progress("PHASH", f"正在并发提取 64 位感知哈希与分辨率元数据 (共 {total_scanned} 张)...", total_files=total_scanned, percent=15)

        def _extract_phash_and_info(entry: Tuple[Path, int, float]) -> Optional[Dict[str, Any]]:
            if _dedup_cancel_event.is_set():
                raise InterruptedError("用户手动中止了相似图扫描")
            p_obj, f_sz, f_mt = entry
            abs_p = os.path.abspath(str(p_obj))
            ext = p_obj.suffix.lower()
            try:
                img = _open_image_or_raw(abs_p)
                if img is None:
                    return None
                with img:
                    w, h = img.size
                    shot_time = None
                    try:
                        exif = img.getexif()
                        if exif:
                            exif_sub = {}
                            try:
                                exif_sub = exif.get_ifd(0x8769) or {}
                            except Exception:
                                pass
                            for tid in (36867, 36868, 306):
                                val = exif_sub.get(tid) or exif.get(tid)
                                if val:
                                    try:
                                        shot_time = datetime.strptime(str(val).strip("\x00 ")[:19], "%Y:%m:%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
                                        break
                                    except ValueError:
                                        pass
                    except Exception:
                        pass
                    phash_val = compute_phash_from_pil(img)
                return {
                    "file_name": p_obj.name,
                    "name": p_obj.name,
                    "path": abs_p,
                    "file_size": f_sz,
                    "size": f_sz,
                    "width": w,
                    "height": h,
                    "resolution": w * h,
                    "mtime": datetime.fromtimestamp(f_mt).strftime("%Y-%m-%d %H:%M:%S") if f_mt > 0 else "",
                    "shot_time": shot_time,
                    "is_raw": ext in RAW_EXTENSIONS,
                    "phash": phash_val,
                }
            except Exception:
                return None

        records: List[Dict[str, Any]] = []
        max_workers = min(8, max(2, os.cpu_count() or 4))
        if total_scanned > 0:
            done_cnt = 0
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = [pool.submit(_extract_phash_and_info, ent) for ent in candidates]
                for fut in as_completed(futs):
                    if _dedup_cancel_event.is_set():
                        raise InterruptedError("用户手动中止了相似图扫描")
                    done_cnt += 1
                    rec = fut.result()
                    if rec is not None:
                        records.append(rec)
                    if done_cnt % 40 == 0 or done_cnt == total_scanned:
                        pct = 15 + int((done_cnt / max(1, total_scanned)) * 75)
                        cur_name = rec["file_name"] if rec else ""
                        update_dedup_progress(
                            "PHASH",
                            f"感知指纹提取中 ({done_cnt}/{total_scanned}): {cur_name}",
                            current_file=cur_name,
                            total_files=total_scanned,
                            percent=pct
                        )

        # 保持路径确定性排序
        records.sort(key=lambda r: r["path"].lower())
        update_dedup_progress("CLUSTERING", "正在执行 NumPy 向量化汉明距离矩阵聚类...", percent=92)

        n = len(records)
        duplicate_groups = []
        total_redundant_files = 0
        total_redundant_bytes = 0

        if n >= 2:
            # 将 N 个 64-bit 整数转换为 (N, 8) uint8 数组，使用分块向量化计算汉明距离（比纯 Python 双重循环快 100 倍以上）
            hash_bytes = np.array([rec["phash"].to_bytes(8, "big") for rec in records], dtype=np.uint8)
            raw_bytes_mat = np.frombuffer(hash_bytes.tobytes(), dtype=np.uint8).reshape(n, 8)

            parent = list(range(n))

            def find(x: int) -> int:
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            def union(a: int, b: int) -> None:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[ra] = rb

            block_sz = 512
            for start in range(0, n, block_sz):
                if _dedup_cancel_event.is_set():
                    raise InterruptedError("用户手动中止了相似图聚类")
                end = min(start + block_sz, n)
                # (B, 1, 8) ^ (1, N-start, 8) -> (B, N-start)
                xor_mat = np.bitwise_xor(raw_bytes_mat[start:end, None, :], raw_bytes_mat[None, start:, :])
                dist_mat = _POPCOUNT_LUT[xor_mat].sum(axis=2)
                rows_idx, cols_idx = np.where(dist_mat <= threshold)
                for r_off, c_off in zip(rows_idx.tolist(), cols_idx.tolist()):
                    abs_i = start + r_off
                    abs_j = start + c_off
                    if abs_j > abs_i:
                        union(abs_i, abs_j)

            raw_clusters: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
            for idx in range(n):
                raw_clusters[find(idx)].append(records[idx])

            def rank_quality(item: Dict[str, Any]):
                is_raw = 1 if item["is_raw"] else 0
                res = item["resolution"]
                sz = item["file_size"]
                is_clean = _is_clean_original_name(item["file_name"])
                has_exif = 1 if item["shot_time"] else 0
                return (is_raw, res, sz, is_clean, has_exif)

            # 中心锚点直径约束拆分：防止连拍渐变链条 (A~B~C~D) 把差异很大的照片误归为一组
            max_anchor_dist = threshold + 2
            final_subgroups: List[List[Dict[str, Any]]] = []
            for items in raw_clusters.values():
                if len(items) < 2:
                    continue
                remaining = sorted(items, key=rank_quality, reverse=True)
                while len(remaining) >= 2:
                    anchor = remaining[0]
                    anchor_h = anchor["phash"]
                    near = [anchor]
                    far = []
                    for other in remaining[1:]:
                        if (anchor_h ^ other["phash"]).bit_count() <= max_anchor_dist:
                            near.append(other)
                        else:
                            far.append(other)
                    if len(near) >= 2:
                        final_subgroups.append(near)
                    remaining = far

            for g_idx, sorted_items in enumerate(final_subgroups, 1):
                anchor_h = sorted_items[0]["phash"]
                group_items = []
                for idx, item in enumerate(sorted_items):
                    is_keep = (idx == 0)
                    dist = (anchor_h ^ item["phash"]).bit_count()
                    sim_pct = round((1.0 - dist / 64.0) * 100, 1)
                    item_copy = {k: v for k, v in item.items() if k != "phash"}
                    item_copy["recommendation"] = "KEEP" if is_keep else "QUARANTINE"
                    item_copy["is_primary"] = is_keep
                    item_copy["hamming_distance"] = dist
                    item_copy["similarity_score"] = sim_pct
                    group_items.append(item_copy)
                    if not is_keep:
                        total_redundant_files += 1
                        total_redundant_bytes += item["file_size"]

                group_redundant_bytes = sum(it["file_size"] for it in group_items if it["recommendation"] == "QUARANTINE")
                duplicate_groups.append({
                    "group_id": f"sim_{g_idx:04d}_{len(sorted_items)}",
                    "type": "SIMILAR",
                    "threshold": threshold,
                    "similarity_score": min(it["similarity_score"] for it in group_items),
                    "potential_freed_bytes": group_redundant_bytes,
                    "primary_file": sorted_items[0]["path"],
                    "items": group_items
                })

        stats = {
            "total_scanned": total_scanned,
            "groups_count": len(duplicate_groups),
            "redundant_count": total_redundant_files,
            "potential_freed_bytes": total_redundant_bytes,
        }

        update_dedup_progress(
            "DONE",
            f"相似图片排查完成！共分析 {total_scanned} 张图片，发现 {len(duplicate_groups)} 组相似",
            total_files=total_scanned,
            percent=100
        )

        result_payload = {
            "mode": "SIMILAR",
            "target_dir": str(primary_root),
            "target_dirs": [str(r) for r in valid_roots],
            "total_scanned_files": total_scanned,
            "duplicate_groups_count": len(duplicate_groups),
            "total_redundant_files": total_redundant_files,
            "total_redundant_bytes": total_redundant_bytes,
            "stats": stats,
            "groups": duplicate_groups
        }
        save_dedup_cache(result_payload)
        return result_payload

    except InterruptedError as ie:
        update_dedup_progress("CANCELLED", str(ie))
        raise
    except Exception as e:
        update_dedup_progress("ERROR", f"相似图分析异常中断: {str(e)}")
        raise
    finally:
        _dedup_run_lock.release()


def get_drive_or_share_root(p: Path) -> Path:
    """获取路径所属的驱动器盘符根目录或网络共享根目录"""
    if p.drive:
        return Path(f"{p.drive}\\")
    if p.anchor:
        return Path(p.anchor)
    abs_p = Path(os.path.abspath(str(p)))
    if abs_p.drive:
        return Path(f"{abs_p.drive}\\")
    if abs_p.anchor:
        return Path(abs_p.anchor)
    return Path(p.parts[0]) if p.parts else p


def quarantine_duplicates(target_dirs: Any, items_to_quarantine: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    安全软隔离：绝不物理删除任何文件！
    平移至各自所在驱动器根目录下的【重复隔离区/批次号/】，并在所有涉及盘符写入完整 dedup_manifest.json。
    """
    valid_roots = normalize_target_dirs(target_dirs)
    primary_drive_root = get_drive_or_share_root(valid_roots[0])
    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")

    moved_records = []
    involved_quarantine_dirs: Set[Path] = {primary_drive_root / QUARANTINE_DIR_NAME / timestamp_str}
    success_count = 0
    fail_count = 0
    freed_bytes = 0

    for item in items_to_quarantine:
        src_path_str = item.get("path")
        if not src_path_str:
            continue
        src = Path(src_path_str)
        if not src.exists():
            fail_count += 1
            continue

        drive_root = get_drive_or_share_root(src)
        try:
            rel_to_drive = src.relative_to(drive_root)
        except ValueError:
            try:
                rel_to_drive = Path(os.path.abspath(str(src))).relative_to(os.path.abspath(str(drive_root)))
            except ValueError:
                rel_to_drive = Path(src.name)

        item_quarantine_dir = drive_root / QUARANTINE_DIR_NAME / timestamp_str
        involved_quarantine_dirs.add(item_quarantine_dir)

        dest = item_quarantine_dir / rel_to_drive
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            counter = 1
            while True:
                cand = dest.parent / f"{dest.stem}_q{counter}{dest.suffix}"
                if not cand.exists():
                    dest = cand
                    break
                counter += 1

        try:
            file_size = src.stat().st_size
            shutil.move(str(src), str(dest))
            success_count += 1
            freed_bytes += file_size
            moved_records.append({
                "file_name": src.name,
                "original_path": os.path.abspath(str(src)),
                "quarantined_path": os.path.abspath(str(dest)),
                "file_size": file_size,
                "moved_at": datetime.now().isoformat()
            })
        except Exception:
            fail_count += 1

    manifest_data = {
        "batch_id": timestamp_str,
        "target_dirs": [str(r) for r in valid_roots],
        "created_at": datetime.now().isoformat(),
        "restored": False,
        "total_quarantined": success_count,
        "freed_bytes": freed_bytes,
        "items": moved_records
    }

    primary_quarantine_dir = primary_drive_root / QUARANTINE_DIR_NAME / timestamp_str
    manifest_paths = []
    for q_dir in involved_quarantine_dirs:
        try:
            q_dir.mkdir(parents=True, exist_ok=True)
            m_file = q_dir / "dedup_manifest.json"
            with open(m_file, "w", encoding="utf-8") as f:
                json.dump(manifest_data, f, ensure_ascii=False, indent=2)
            manifest_paths.append(str(m_file))
        except Exception:
            pass

    primary_manifest = primary_quarantine_dir / "dedup_manifest.json"
    return {
        "status": "SUCCESS",
        "batch_id": timestamp_str,
        "quarantine_dir": str(primary_quarantine_dir),
        "manifest_path": str(primary_manifest),
        "all_manifests": manifest_paths,
        "quarantined_count": success_count,
        "failed_count": fail_count,
        "freed_bytes": freed_bytes
    }


def restore_quarantined(manifest_path_str: str) -> Dict[str, Any]:
    """
    一键原路无损撤回还原：
    保护原位置可能新增的同名文件（绝不覆盖），并在还原完成后更新清单状态。
    """
    manifest_file = Path(manifest_path_str)
    if not manifest_file.exists():
        raise ValueError(f"清单文件不存在: {manifest_path_str}")

    with open(manifest_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    restored_count = 0
    fail_count = 0

    for item in data.get("items", []):
        if item.get("item_restored"):
            continue
        q_path = Path(item["quarantined_path"])
        orig_path = Path(item["original_path"])

        if q_path.exists():
            orig_path.parent.mkdir(parents=True, exist_ok=True)
            target_restore = orig_path
            if target_restore.exists():
                # 原路径已有新文件，改名还原保留两份防覆盖
                target_restore = orig_path.parent / f"{orig_path.stem}_restored_{data.get('batch_id', 'bak')}{orig_path.suffix}"
            try:
                shutil.move(str(q_path), str(target_restore))
                item["item_restored"] = True
                restored_count += 1
            except Exception:
                fail_count += 1
        elif orig_path.exists():
            # 已经被跨盘关联清单还原过
            item["item_restored"] = True
        else:
            fail_count += 1

    if fail_count == 0:
        data["restored"] = True
        data["restored_at"] = datetime.now().isoformat()
    try:
        with open(manifest_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    return {
        "status": "SUCCESS",
        "batch_id": data.get("batch_id"),
        "restored_count": restored_count,
        "fail_count": fail_count
    }


# 真正的 OrderedDict LRU 内存缓存 + 磁盘持久化二级缓存
_thumb_cache: "OrderedDict[str, bytes]" = OrderedDict()
_thumb_cache_lock = threading.Lock()
_MAX_THUMB_CACHE = 800
_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".insv", ".flv", ".wmv", ".m4v", ".ts", ".mts", ".m2ts"}


def generate_thumbnail_bytes(
    file_path: str,
    max_size: Tuple[int, int] = (320, 320),
    quality: int = 80
) -> Optional[bytes]:
    """
    全媒体格式双级缓存高速预览引擎：
    1. OrderedDict 真 LRU 内存缓存 + 本地磁盘持久化二级缓存（二次打开 0ms 秒出，免重复读取远端 NAS）；
    2. 自动执行 EXIF 方向转正（彻底修复竖构图照片横倒 90° 问题）；
    3. 原生支持主流相机 RAW 内嵌高清预览提取与视频智能跳黑帧抽帧（严格释放 VideoCapture 句柄）。
    """
    abs_p = os.path.abspath(file_path)
    cache_variant = f"{max_size[0]}x{max_size[1]}"
    mem_key = f"{os.path.normcase(abs_p)}::{cache_variant}"

    with _thumb_cache_lock:
        if mem_key in _thumb_cache:
            _thumb_cache.move_to_end(mem_key)
            return _thumb_cache[mem_key]

    p = Path(abs_p)
    if not p.exists() or not p.is_file():
        return None

    try:
        st = p.stat()
        disk_token = hashlib.blake2b(
            f"{os.path.normcase(abs_p)}::{st.st_size}::{int(st.st_mtime)}::{cache_variant}".encode("utf-8"),
            digest_size=12
        ).hexdigest()
        disk_cache_file = THUMB_CACHE_DIR / f"{disk_token}.jpg"
        if disk_cache_file.exists():
            cached_bytes = disk_cache_file.read_bytes()
            if cached_bytes:
                with _thumb_cache_lock:
                    _thumb_cache[mem_key] = cached_bytes
                    if len(_thumb_cache) > _MAX_THUMB_CACHE:
                        _thumb_cache.popitem(last=False)
                return cached_bytes
    except OSError:
        disk_cache_file = None

    ext = p.suffix.lower()
    res_bytes: Optional[bytes] = None

    # 1. 视频类素材（确保异常情况下也 100% 释放句柄）
    if ext in _VIDEO_EXTENSIONS:
        cap = None
        try:
            cap = cv2.VideoCapture(abs_p)
            if cap.isOpened():
                total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                target_frame = min(20, max(0, total_frames // 5)) if total_frames > 25 else 0
                cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
                ret, frame = cap.read()
                if not ret or frame is None:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ret, frame = cap.read()

                if ret and frame is not None:
                    h, w = frame.shape[:2]
                    scale = min(max_size[0] / max(w, 1), max_size[1] / max(h, 1), 1.0)
                    new_w, new_h = max(int(w * scale), 1), max(int(h * scale), 1)
                    resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
                    success, enc = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
                    if success:
                        res_bytes = enc.tobytes()
        except Exception:
            pass
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    # 2. 图片与相机 RAW 素材（含方向自动转正与内嵌 JPEG 提取）
    if res_bytes is None:
        try:
            img = _open_image_or_raw(abs_p)
            if img is not None:
                with img:
                    img.thumbnail(max_size, Image.Resampling.LANCZOS if max_size[0] > 600 else Image.Resampling.BILINEAR)
                    buf = io.BytesIO()
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                    img.save(buf, format="JPEG", quality=quality)
                    res_bytes = buf.getvalue()
        except Exception:
            pass

    if res_bytes:
        if disk_cache_file is not None:
            try:
                disk_cache_file.write_bytes(res_bytes)
            except OSError:
                pass
        with _thumb_cache_lock:
            _thumb_cache[mem_key] = res_bytes
            if len(_thumb_cache) > _MAX_THUMB_CACHE:
                _thumb_cache.popitem(last=False)

    return res_bytes
