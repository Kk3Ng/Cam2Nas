import os
import re
import threading
import datetime as dt_module
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Set

from ..config import (
    ALL_SUPPORTED_EXTENSIONS,
    DEFAULT_PATH_TEMPLATE,
    IGNORED_DIR_NAMES,
    IGNORED_FILE_NAMES,
)
from .hasher import compute_file_hash, compute_quick_fingerprint
from .metadata_service import extract_metadata
from .pairing_service import identify_asset_pairs
from ..database import get_readonly_db

# 8MB 阈值：小于等于 8MB 的小文件在扫描期直接算全量哈希；大于 8MB 大文件使用首中尾快速指纹免全盘读卡
LARGE_FILE_THRESHOLD = 8 * 1024 * 1024

# 相机卡内部非用户媒体的固件索引目录与索引文件名（忽略且不计入未知用户文件告警）
CAMERA_SYSTEM_DIRS: Set[str] = {
    "thmbnl", "avf_info", "canonmsc", "misc", "idx", "leica_info", "nikon"
}
CAMERA_INDEX_EXTS: Set[str] = {
    ".bdm", ".mpl", ".cpi", ".dat", ".bin", ".ind", ".rif", ".bup", ".ifo", ".sav"
}
CAMERA_INDEX_FILENAMES: Set[str] = {
    "mediapro.xml", "status.bin", "index.bdm", "movieobj.bdm", "discinfo.bdm"
}

_WIN_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _norm_abs(p: Path) -> str:
    """纯字符串层面的绝对路径规范化，避免对大量尚未创建的远程 SMB 路径调用缓慢的 Path.resolve()"""
    return os.path.abspath(str(p))


def sanitize_filename_part(name: str) -> str:
    """清理路径段中的非法字符、控制字符与 Windows 保留设备名"""
    if not name:
        return "Unknown"
    cleaned = re.sub(r'[\x00-\x1f\x7f\\/:*?"<>|]', "_", str(name).strip())
    cleaned = cleaned.strip(". ")
    if not cleaned:
        return "Unknown"
    stem_upper = cleaned.split(".")[0].upper()
    if stem_upper in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def cluster_consecutive_dates(dates: List[dt_module.date]) -> Dict[dt_module.date, str]:
    """
    输入一组日期列表，将连续多天 (相隔 1 天) 合并为 YYYY-MM-DD~YYYY-MM-DD，单日保留 YYYY-MM-DD。
    """
    if not dates:
        return {}

    sorted_dates = sorted(list(set(dates)))
    clusters: List[List[dt_module.date]] = []
    current_cluster = [sorted_dates[0]]

    for i in range(1, len(sorted_dates)):
        prev_d = sorted_dates[i - 1]
        curr_d = sorted_dates[i]
        if (curr_d - prev_d).days == 1:
            current_cluster.append(curr_d)
        else:
            clusters.append(current_cluster)
            current_cluster = [curr_d]
    clusters.append(current_cluster)

    result: Dict[dt_module.date, str] = {}
    for cluster in clusters:
        if len(cluster) == 1:
            range_str = cluster[0].strftime("%Y-%m-%d")
        else:
            range_str = f"{cluster[0].strftime('%Y-%m-%d')}~{cluster[-1].strftime('%Y-%m-%d')}"
        for d in cluster:
            result[d] = range_str
    return result


def detect_existing_event_folders(target_dir: Path, shot_dates: List[str]) -> Dict[str, Dict[str, Any]]:
    """
    智能嗅探目标目录（根目录及对应年份子目录）中已存在的按日期命名的文件夹，支持多设备合流归档。
    """
    if not shot_dates or not target_dir.exists():
        return {}

    search_dirs: List[Tuple[Path, str]] = [(target_dir, "")]
    years = {d_str.split("-")[0] for d_str in shot_dates if len(d_str) >= 4 and d_str[:4].isdigit()}

    for y in sorted(years):
        y_dir = target_dir / y
        if y_dir.exists() and y_dir.is_dir():
            search_dirs.append((y_dir, y))

    existing_folders: List[Tuple[str, str, str, str, str]] = []
    pattern_range = re.compile(r"^(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})_(.+)$")
    pattern_single = re.compile(r"^(\d{4}-\d{2}-\d{2})_(.+)$")

    for dir_path, rel_parent in search_dirs:
        try:
            with os.scandir(dir_path) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        name = entry.name
                        m_rng = pattern_range.match(name)
                        if m_rng:
                            start_d, end_d, ev = m_rng.group(1), m_rng.group(2), m_rng.group(3).strip()
                            if ev:
                                existing_folders.append((name, start_d, end_d, ev, rel_parent))
                            continue
                        m_sgl = pattern_single.match(name)
                        if m_sgl:
                            start_d, ev = m_sgl.group(1), m_sgl.group(2).strip()
                            if ev:
                                existing_folders.append((name, start_d, start_d, ev, rel_parent))
        except Exception:
            continue

    matched_results: Dict[str, Dict[str, Any]] = {}
    for d_str in shot_dates:
        single_match = None
        range_match = None
        for name, start_d, end_d, ev, rel_parent in existing_folders:
            if start_d == end_d == d_str:
                single_match = {
                    "event_name": ev,
                    "folder_name": name,
                    "date_range": d_str,
                    "relative_parent": rel_parent
                }
                break
            elif start_d <= d_str <= end_d and not range_match:
                range_match = {
                    "event_name": ev,
                    "folder_name": name,
                    "date_range": f"{start_d}~{end_d}",
                    "relative_parent": rel_parent
                }

        best = single_match or range_match
        if best:
            matched_results[d_str] = best

    return matched_results


def render_target_relative_path(
    template: str,
    shot_time: datetime,
    event_name: Optional[str],
    device_name: Optional[str],
    original_name: str,
    date_range_str: Optional[str] = None
) -> str:
    """
    根据规则模板渲染 NAS 目标相对路径。
    修复跨年连续行程（如 2026-12-31~2027-01-02）年份归属分裂问题：当年份跟随区间时，取区间起始年。
    """
    raw_template = template.strip().replace("\\", "/")
    effective_date_range = date_range_str or shot_time.strftime("%Y-%m-%d")

    # 若属于合并日期区间，年份与基准年对齐区间起始年，防止同一跨年行程文件夹被拆进两个年份目录
    anchor_year = shot_time.year
    if date_range_str and len(date_range_str) >= 4 and date_range_str[:4].isdigit():
        anchor_year = int(date_range_str[:4])

    if not event_name or not event_name.strip():
        raw_template = raw_template.replace("{Event}", "")
    else:
        safe_event = sanitize_filename_part(event_name.strip())
        raw_template = raw_template.replace("{Event}", safe_event)

    safe_device = sanitize_filename_part(device_name or "GenericCamera")
    safe_orig_name = sanitize_filename_part(original_name)

    mapping = {
        "{YYYY}": f"{anchor_year:04d}",
        "{YY}": f"{anchor_year % 100:02d}",
        "{MM}": f"{shot_time.month:02d}",
        "{DD}": f"{shot_time.day:02d}",
        "{YYYY-MM-DD}": effective_date_range,
        "{DateRange}": effective_date_range,
        "{YYYYMMDD}": shot_time.strftime("%Y%m%d"),
        "{Device}": safe_device,
        "{Year}": f"{anchor_year:04d}",
        "{Month}": f"{shot_time.month:02d}",
        "{Day}": f"{shot_time.day:02d}",
    }

    has_original_name_tag = "{OriginalName}" in raw_template
    if has_original_name_tag:
        mapping["{OriginalName}"] = safe_orig_name
        path_str = raw_template
        for k, v in mapping.items():
            path_str = path_str.replace(k, v)
        path_str = re.sub(r"/+", "/", path_str).strip("/")
        raw_parts = [p for p in path_str.split("/") if p]
        parts = [
            sanitize_filename_part(p) if idx < len(raw_parts) - 1 else p
            for idx, p in enumerate(raw_parts)
        ]
        return "/".join(parts)
    else:
        path_str = raw_template
        for k, v in mapping.items():
            path_str = path_str.replace(k, v)
        path_str = re.sub(r"/+", "/", path_str).strip("/")
        parts = [sanitize_filename_part(p) for p in path_str.split("/") if p]
        relative_dir = "/".join(parts)
        return f"{relative_dir}/{safe_orig_name}" if relative_dir else safe_orig_name


def _query_ledger_by_hashes(hashes: Set[str]) -> Dict[str, Dict[str, Any]]:
    """按需分块查询 SQLite ledger，避免每次扫描将数万条全表数据拉入内存"""
    if not hashes:
        return {}
    hash_list = list(hashes)
    result: Dict[str, Dict[str, Any]] = {}
    batch_size = 500
    with get_readonly_db() as conn:
        cursor = conn.cursor()
        for i in range(0, len(hash_list), batch_size):
            chunk = hash_list[i: i + batch_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = cursor.execute(
                f"SELECT file_hash, target_path, imported_at FROM ledger WHERE file_hash IN ({placeholders})",
                chunk
            ).fetchall()
            for r in rows:
                result[r["file_hash"]] = dict(r)
    return result


def plan_intake_batch(
    source_dir: str,
    target_dir: str,
    template: str = DEFAULT_PATH_TEMPLATE,
    event_name: Optional[str] = None,
    device_override: Optional[str] = None,
    date_events: Optional[Dict[str, str]] = None,
    item_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
    progress_callback: Optional[Any] = None,
    cancel_check: Optional[Any] = None
) -> Dict[str, Any]:
    """
    全盘无盲区扫描源目录、多线程并发提取元数据与源指纹、配对同步、比对总账与目标冲突，生成预览计划。
    核心安全升级：
    1. 彻底废除粗暴丢弃根目录其他文件夹的 DCIM 强收敛逻辑，完整覆盖 Sony /PRIVATE/M4ROOT/CLIP、AVCHD 等所有相机视频目录；
    2. 统计并如实报告未识别的非媒体用户文件 (unrecognized_files) 与不可读错误文件，绝不漏报或误报可格式化整卡；
    3. 先执行 RAW+JPG/Sidecar 配对同步时间与机型，再按天聚类与渲染路径，确保伴生 .xmp 永不失散；
    4. 优先结合历史总账查重，杜绝增量扫描时已改名冲突文件无限繁殖 _collision_ 副本。
    """
    src = Path(source_dir.strip())
    tgt = Path(target_dir.strip())

    if not src.exists() or not src.is_dir():
        raise ValueError(f"源目录不存在或不是文件夹: {source_dir}")

    # Expand Windows short names and directory junctions once at the scan root.
    src = src.resolve()
    src_abs = str(src)
    tgt_abs = _norm_abs(tgt)

    candidate_entries: List[Tuple[Path, Optional[os.stat_result]]] = []
    unrecognized_files: List[Dict[str, Any]] = []
    scan_errors: List[Dict[str, Any]] = []

    # 1. 全目录树快速遍历（兼顾 Sony M4ROOT / AVCHD / DCIM / 子文件夹，精准过滤系统垃圾）
    stack = [src]
    while stack:
        if cancel_check and cancel_check():
            raise InterruptedError("用户手动中止了扫描规划")
        curr_dir = stack.pop()
        try:
            with os.scandir(curr_dir) as it:
                sub_dirs = []
                # 先收集当前目录的所有主文件名，以便判断 .xml 是否是伴生文件（如 Sony C0001M01.XML 对应 C0001.MP4）
                entries_list = list(it)
                dir_stems_lower = {
                    os.path.splitext(e.name)[0].lower()
                    for e in entries_list
                    if e.is_file(follow_symlinks=False) and os.path.splitext(e.name)[1].lower() != ".xml"
                }

                for entry in entries_list:
                    name = entry.name
                    name_lower = name.lower()

                    if name.startswith(".") or name.startswith("$") or name.startswith("~$"):
                        continue
                    if name_lower in IGNORED_FILE_NAMES:
                        continue

                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name_lower in IGNORED_DIR_NAMES or name_lower in CAMERA_SYSTEM_DIRS:
                                continue
                            sub_dirs.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            p = Path(entry.path)
                            ext = p.suffix.lower()

                            if name_lower in CAMERA_INDEX_FILENAMES or ext in CAMERA_INDEX_EXTS:
                                continue

                            # 对 .xml 仅当存在对应视频/照片主文件时才作为伴生元数据导入，忽略固件配置 XML
                            if ext == ".xml":
                                stem_l = p.stem.lower()
                                m_sony = re.match(r"^(c\d{4})m\d{2}$", stem_l)
                                canonical = m_sony.group(1) if m_sony else stem_l
                                if canonical not in dir_stems_lower:
                                    continue

                            st = entry.stat(follow_symlinks=False)
                            if ext in ALL_SUPPORTED_EXTENSIONS:
                                if "log" in name_lower and ext in {".txt", ".dat", ".xml"}:
                                    continue
                                candidate_entries.append((p, st))
                            else:
                                # 记录存储卡上发现的非媒体用户文件（如文档、压缩包等），防止误判整卡可格
                                unrecognized_files.append({
                                    "path": _norm_abs(p),
                                    "file_name": name,
                                    "file_size": st.st_size,
                                    "ext": ext or "(无后缀)"
                                })
                    except (PermissionError, OSError) as entry_err:
                        scan_errors.append({
                            "source_path": _norm_abs(Path(entry.path)),
                            "file_name": name,
                            "error": f"无法访问或读取文件属性: {entry_err}"
                        })
                # 保持稳定顺序遍历
                for sd in sorted(sub_dirs, key=lambda x: x.name.lower(), reverse=True):
                    stack.append(sd)
        except (PermissionError, OSError) as dir_err:
            if curr_dir == src:
                raise ValueError(f"无法读取源目录: {dir_err}") from dir_err
            scan_errors.append({
                "source_path": _norm_abs(curr_dir),
                "file_name": curr_dir.name,
                "error": f"子目录拒绝访问或损坏: {dir_err}"
            })

    candidate_entries.sort(key=lambda x: str(x[0]).lower())
    total_candidates = len(candidate_entries)

    # 规范化 item_overrides 键（大小写不敏感兼容 Windows 路径）
    norm_overrides: Dict[str, Dict[str, Any]] = {}
    if item_overrides:
        for k, v in item_overrides.items():
            norm_overrides[os.path.normcase(str(Path(k).resolve()))] = v

    # 2. 多线程并发提取元数据 & 计算源哈希/快速指纹
    def _analyze_single(idx_and_entry: Tuple[int, Tuple[Path, Optional[os.stat_result]]]) -> Tuple[int, Dict[str, Any]]:
        idx, (p, st) = idx_and_entry
        if cancel_check and cancel_check():
            raise InterruptedError("用户手动中止了扫描规划")
        src_path_str = _norm_abs(p)
        try:
            meta = extract_metadata(str(p), pre_stat=st)
            file_size = meta.get("file_size", 0)

            if file_size <= LARGE_FILE_THRESHOLD:
                file_hash = compute_file_hash(str(p), cancel_check=cancel_check)
                quick_fp = None
            else:
                file_hash = None
                quick_fp = compute_quick_fingerprint(str(p))

            meta["source_path"] = src_path_str
            meta["file_hash"] = file_hash
            meta["quick_fingerprint"] = quick_fp

            effective_device = device_override.strip() if (device_override and device_override.strip()) else meta["model"]
            meta["effective_device"] = effective_device

            shot_dt = meta["shot_time"] or datetime.now()
            meta["shot_date"] = shot_dt.strftime("%Y-%m-%d")
            meta["shot_dt"] = shot_dt
            meta["shot_date_obj"] = shot_dt.date()

            ov = norm_overrides.get(os.path.normcase(src_path_str), {})
            meta["custom_event"] = ov.get("custom_event")
            meta["is_excluded"] = bool(ov.get("excluded", False))
            return idx, meta
        except InterruptedError:
            raise
        except Exception as e:
            sz = st.st_size if st else (p.stat().st_size if p.exists() else 0)
            return idx, {
                "source_path": src_path_str,
                "file_name": p.name,
                "file_ext": p.suffix.lower(),
                "file_size": sz,
                "file_type": "ERROR",
                "shot_time": datetime.now(),
                "make": "Unknown",
                "model": "Unknown",
                "effective_device": "Unknown",
                "relative_target_path": f"_errors/{p.name}",
                "target_path": _norm_abs(tgt / "_errors" / p.name),
                "file_hash": None,
                "quick_fingerprint": None,
                "error": str(e)
            }

    ordered_results: List[Optional[Dict[str, Any]]] = [None] * total_candidates
    done_counter = 0
    counter_lock = threading.Lock()
    max_workers = min(8, max(2, os.cpu_count() or 4))

    if total_candidates > 0:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_analyze_single, (i, entry)) for i, entry in enumerate(candidate_entries)]
            for fut in as_completed(futures):
                idx, rec = fut.result()
                ordered_results[idx] = rec
                with counter_lock:
                    done_counter += 1
                    cur_done = done_counter
                if progress_callback:
                    progress_callback(cur_done, total_candidates, rec.get("file_name", ""))

    raw_records: List[Dict[str, Any]] = [r for r in ordered_results if r is not None]

    # 将目录扫描阶段捕获到的不可读错误项一并加入，严禁漏报
    for s_err in scan_errors:
        raw_records.append({
            "source_path": s_err["source_path"],
            "file_name": s_err["file_name"],
            "file_ext": Path(s_err["file_name"]).suffix.lower(),
            "file_size": 0,
            "file_type": "ERROR",
            "shot_time": datetime.now(),
            "make": "Unknown",
            "model": "Unknown",
            "effective_device": "Unknown",
            "relative_target_path": f"_errors/{s_err['file_name']}",
            "target_path": _norm_abs(tgt / "_errors" / s_err["file_name"]),
            "file_hash": None,
            "quick_fingerprint": None,
            "error": s_err["error"]
        })

    # 3. 提前执行 RAW+JPEG 及 Sidecar 伴生文件配对（让伴生文件对齐主文件的时间与设备，确保归入同一目录）
    paired_records = identify_asset_pairs(raw_records)

    # 4. 计算每日事件与按天统计
    daily_map: Dict[str, Dict[str, Any]] = {}
    for meta in paired_records:
        if meta.get("file_type") == "ERROR":
            continue
        date_key = meta["shot_date"]
        custom_event = meta.get("custom_event")
        if custom_event and str(custom_event).strip():
            specific_event = str(custom_event).strip()
        elif date_events and date_key in date_events and date_events[date_key].strip():
            specific_event = date_events[date_key].strip()
        elif event_name and event_name.strip():
            specific_event = event_name.strip()
        else:
            specific_event = None
        meta["effective_event"] = specific_event

        if date_key not in daily_map:
            daily_map[date_key] = {
                "date": date_key,
                "count": 0,
                "size": 0,
                "devices": set(),
                "event_name": (
                    date_events[date_key].strip()
                    if (date_events and date_key in date_events and date_events[date_key].strip())
                    else (event_name.strip() if (event_name and event_name.strip()) else "")
                )
            }
        daily_map[date_key]["count"] += 1
        daily_map[date_key]["size"] += meta["file_size"]
        daily_map[date_key]["devices"].add(meta["effective_device"])

    # 4.5 智能嗅探 NAS 目标目录上已存在的同日/同区间事件文件夹
    detected_existing = detect_existing_event_folders(tgt, list(daily_map.keys()))
    for date_key, d_info in daily_map.items():
        if date_key in detected_existing:
            matched = detected_existing[date_key]
            d_info["detected_existing_folder"] = matched["folder_name"]
            d_info["detected_existing_event"] = matched["event_name"]
            d_info["detected_existing_range"] = matched["date_range"]

            user_has_custom_date_event = bool(date_events and date_events.get(date_key) and date_events[date_key].strip())
            user_has_global_event = bool(event_name and event_name.strip())

            if not user_has_custom_date_event and not user_has_global_event:
                d_info["event_name"] = matched["event_name"]
                d_info["is_auto_matched"] = True
                for r in paired_records:
                    if r.get("shot_date") == date_key and not r.get("custom_event"):
                        r["effective_event"] = matched["event_name"]

    # 5. 连续多天同事件合并 (Date Range Clustering)
    event_groups: Dict[str, List[dt_module.date]] = {}
    for item in paired_records:
        if item.get("file_type") != "ERROR" and not item.get("is_excluded"):
            ev = item.get("effective_event")
            d_obj = item.get("shot_date_obj")
            if ev and d_obj:
                event_groups.setdefault(ev, []).append(d_obj)

    date_range_lookup: Dict[Tuple[dt_module.date, Optional[str]], str] = {}
    for ev, dates in event_groups.items():
        clusters = cluster_consecutive_dates(dates)
        for d_obj, range_str in clusters.items():
            date_range_lookup[(d_obj, ev)] = range_str

    for date_key, d_info in daily_map.items():
        try:
            d_obj = datetime.strptime(date_key, "%Y-%m-%d").date()
        except Exception:
            d_obj = None
        ev = d_info.get("event_name")
        if d_info.get("is_auto_matched") and d_info.get("detected_existing_range"):
            range_str = d_info["detected_existing_range"]
            if d_obj and ev:
                date_range_lookup[(d_obj, ev)] = range_str
        else:
            range_str = date_range_lookup.get((d_obj, ev), date_key) if d_obj and ev else date_key
        d_info["date_range"] = range_str
        d_info["merged_folder"] = f"{range_str}_{ev}" if ev else f"{range_str}_"

    # 6. 渲染目标相对路径及绝对路径
    for item in paired_records:
        if item.get("file_type") == "ERROR":
            continue
        d_obj = item.get("shot_date_obj")
        ev = item.get("effective_event")
        range_str = date_range_lookup.get((d_obj, ev), item.get("shot_date")) if d_obj and ev else item.get("shot_date")

        rel_path = render_target_relative_path(
            template=template,
            shot_time=item.get("shot_dt") or datetime.now(),
            event_name=ev,
            device_name=item.get("effective_device"),
            original_name=item.get("file_name") or Path(item["source_path"]).name,
            date_range_str=range_str
        )
        item["relative_target_path"] = rel_path
        item["target_path"] = _norm_abs(tgt / Path(rel_path))

    # 7. 按需查询历史总账哈希并建立存在性缓存（避免重复对同一目标路径执行远程 exists()）
    candidate_hashes = {it["file_hash"] for it in paired_records if it.get("file_hash")}
    history_hash_map = _query_ledger_by_hashes(candidate_hashes)
    exists_cache: Dict[str, bool] = {}

    def _cached_exists(p_str: str) -> bool:
        if p_str not in exists_cache:
            try:
                exists_cache[p_str] = os.path.exists(p_str)
            except OSError:
                exists_cache[p_str] = False
        return exists_cache[p_str]

    def _build_unique_collision_target(orig_target: Path, token: str, reserved: Dict[str, Any]) -> Tuple[Path, str]:
        stem = orig_target.stem
        suffix = orig_target.suffix
        idx = 0
        while True:
            extra = f"_{idx}" if idx > 0 else ""
            safe_new_name = f"{stem}_collision_{token}{extra}{suffix}"
            cand = orig_target.parent / safe_new_name
            cand_abs = _norm_abs(cand)
            cand_key = os.path.normcase(cand_abs)
            if not _cached_exists(cand_abs) and cand_key not in reserved:
                rel = os.path.relpath(cand_abs, tgt_abs).replace("\\", "/")
                return Path(cand_abs), rel
            idx += 1

    planned_items: List[Dict[str, Any]] = []
    reserved_batch_targets: Dict[str, Dict[str, Any]] = {}

    stats: Dict[str, Any] = {
        "total_files": len(paired_records),
        "total_bytes": 0,
        "copy_count": 0,
        "copy_bytes": 0,
        "skip_duplicate_count": 0,
        "skip_duplicate_bytes": 0,
        "conflict_count": 0,
        "excluded_count": 0,
        "error_count": 0,
        "unrecognized_count": len(unrecognized_files),
        "paired_groups_count": 0,
        "min_date": None,
        "max_date": None,
        "devices": set()
    }

    seen_pair_ids = set()

    for item in paired_records:
        if item.get("error"):
            item["action"] = "ERROR"
            item["status"] = "FAILED"
            stats["error_count"] += 1
            planned_items.append(item)
            continue

        file_size = item["file_size"]
        file_hash = item.get("file_hash")
        quick_fp = item.get("quick_fingerprint")
        shot_time = item["shot_time"]
        stats["total_bytes"] += file_size
        stats["devices"].add(item["effective_device"])

        if shot_time:
            time_str = shot_time.isoformat()
            if not stats["min_date"] or time_str < stats["min_date"]:
                stats["min_date"] = time_str
            if not stats["max_date"] or time_str > stats["max_date"]:
                stats["max_date"] = time_str

        if item.get("pair_group_id") and item["pair_group_id"] not in seen_pair_ids:
            seen_pair_ids.add(item["pair_group_id"])
            stats["paired_groups_count"] += 1

        target_file = Path(item["target_path"])
        action = "COPY"
        target_key = os.path.normcase(str(target_file))

        # 优先检查：如果历史总账中已成功导入过完全相同 Hash 且 NAS 物理文件仍真实存在（包括曾被冲突改名的文件），直接跳过！
        if file_hash and file_hash in history_hash_map:
            hist = history_hash_map[file_hash]
            hist_target_str = hist.get("target_path", "")
            if hist_target_str and _cached_exists(hist_target_str):
                action = "SKIP_DUPLICATE"
                item["duplicate_reason"] = f"历史总账已核验入库且 NAS 物理文件完好: {hist_target_str}"
            else:
                item["duplicate_reason"] = "历史总账曾有记录但目标物理文件已不存在，重新执行安全备份"

        # 批次内多源映射到同一目标路径冲突检测
        if action == "COPY" and target_key in reserved_batch_targets:
            existing_target_info = reserved_batch_targets[target_key]
            is_same_content = False
            if file_hash and existing_target_info.get("file_hash"):
                is_same_content = (existing_target_info["file_hash"] == file_hash)
            elif file_size == existing_target_info.get("file_size"):
                if quick_fp and existing_target_info.get("quick_fp"):
                    is_same_content = (quick_fp == existing_target_info["quick_fp"])

            if is_same_content:
                action = "SKIP_DUPLICATE"
                item["duplicate_reason"] = "同一批次中存在相同内容与指纹的完全重复素材"
            else:
                stem = target_file.stem
                suffix = target_file.suffix
                counter = 1
                while True:
                    safe_new_name = f"{stem}_{counter}{suffix}"
                    candidate_target = target_file.parent / safe_new_name
                    cand_abs = _norm_abs(candidate_target)
                    cand_key = os.path.normcase(cand_abs)
                    if not _cached_exists(cand_abs) and cand_key not in reserved_batch_targets:
                        break
                    counter += 1
                item["target_path"] = cand_abs
                item["relative_target_path"] = os.path.relpath(cand_abs, tgt_abs).replace("\\", "/")
                target_file = Path(cand_abs)
                target_key = cand_key
                action = "RESOLVE_CONFLICT"
                item["conflict_reason"] = f"批次内同名冲突，已自动更名为 {safe_new_name} 保留两份"

        # 目标磁盘上已存在同名文件检测
        if action == "COPY" and _cached_exists(str(target_file)):
            try:
                target_size = target_file.stat().st_size
                hash_token = file_hash[:6] if file_hash else (quick_fp[4:10] if quick_fp else "diff")

                if target_size != file_size:
                    new_tgt, new_rel = _build_unique_collision_target(target_file, hash_token, reserved_batch_targets)
                    item["target_path"] = str(new_tgt)
                    item["relative_target_path"] = new_rel
                    action = "RESOLVE_CONFLICT"
                    item["conflict_reason"] = "目标已存在同名但大小不同的文件，已自动改名保留两份"
                    target_file = new_tgt
                    target_key = os.path.normcase(str(new_tgt))
                else:
                    if file_hash:
                        target_existing_hash = compute_file_hash(str(target_file), cancel_check=cancel_check)
                        if target_existing_hash == file_hash:
                            action = "SKIP_DUPLICATE"
                            item["duplicate_reason"] = "目标已存在相同内容文件 (按全量哈希一致判定重复)"
                        else:
                            new_tgt, new_rel = _build_unique_collision_target(target_file, hash_token, reserved_batch_targets)
                            item["target_path"] = str(new_tgt)
                            item["relative_target_path"] = new_rel
                            action = "RESOLVE_CONFLICT"
                            item["conflict_reason"] = "目标存在同名但不同内容文件，已自动改名保留两份防覆盖"
                            target_file = new_tgt
                            target_key = os.path.normcase(str(new_tgt))
                    else:
                        target_qfp = compute_quick_fingerprint(str(target_file))
                        if target_qfp and target_qfp == quick_fp:
                            action = "SKIP_DUPLICATE"
                            item["duplicate_reason"] = "按指纹判断重复 (目标存在相同大小与首中尾指纹文件)"
                        else:
                            new_tgt, new_rel = _build_unique_collision_target(target_file, hash_token, reserved_batch_targets)
                            item["target_path"] = str(new_tgt)
                            item["relative_target_path"] = new_rel
                            action = "RESOLVE_CONFLICT"
                            item["conflict_reason"] = "目标存在同名但不同指纹文件，已自动改名保留两份防覆盖"
                            target_file = new_tgt
                            target_key = os.path.normcase(str(new_tgt))
            except InterruptedError:
                raise
            except Exception as ex:
                # 读取失败绝不当作允许覆盖的依据！记录为 ERROR 阻断盲目操作
                item["error"] = f"目标同名文件比对读取失败: {ex}"
                action = "ERROR"

        if item.get("is_excluded"):
            action = "EXCLUDED"
            item["duplicate_reason"] = "用户手动设为排除/暂不导入"

        if action in ("COPY", "RESOLVE_CONFLICT"):
            reserved_batch_targets[target_key] = {
                "file_hash": file_hash,
                "quick_fp": quick_fp,
                "file_size": file_size
            }

        if action == "COPY":
            stats["copy_count"] += 1
            stats["copy_bytes"] += file_size
        elif action == "SKIP_DUPLICATE":
            stats["skip_duplicate_count"] += 1
            stats["skip_duplicate_bytes"] += file_size
        elif action == "RESOLVE_CONFLICT":
            stats["conflict_count"] += 1
            stats["copy_count"] += 1
            stats["copy_bytes"] += file_size
        elif action == "EXCLUDED":
            stats["excluded_count"] += 1
        elif action == "ERROR":
            stats["error_count"] += 1

        item["action"] = action
        if action in ("COPY", "RESOLVE_CONFLICT"):
            item["status"] = "PENDING"
        elif action == "ERROR":
            item["status"] = "FAILED"
        else:
            item["status"] = "SKIPPED"
        planned_items.append(item)

    stats["devices"] = sorted(list(stats["devices"]))

    daily_breakdown = [
        {
            "date": k,
            "count": v["count"],
            "size_bytes": v["size"],
            "devices": sorted(list(v["devices"])),
            "event_name": v["event_name"],
            "date_range": v.get("date_range", k),
            "merged_folder": v.get("merged_folder", f"{k}_"),
            "detected_existing_folder": v.get("detected_existing_folder"),
            "detected_existing_event": v.get("detected_existing_event"),
            "is_auto_matched": bool(v.get("is_auto_matched", False)),
        }
        for k, v in sorted(daily_map.items())
    ]

    # 构建最终 NAS 目标目录树结构（补齐完整配对与原因字段供前端筛选与徽章渲染）
    tree_map: Dict[str, Dict[str, Any]] = {}
    for item in planned_items:
        if item.get("action") == "EXCLUDED":
            folder_key = "[已排除 / 暂不导入本次]"
        elif item.get("action") == "ERROR":
            folder_key = "[扫描异常 / 需人工检查]"
        else:
            rel_parts = (item.get("relative_target_path") or "").split("/")
            folder_key = "/".join(rel_parts[:-1]) if len(rel_parts) > 1 else "/"

        if folder_key not in tree_map:
            tree_map[folder_key] = {
                "folder_path": folder_key,
                "file_count": 0,
                "total_bytes": 0,
                "is_excluded_group": (item.get("action") == "EXCLUDED"),
                "is_error_group": (item.get("action") == "ERROR"),
                "items": []
            }
        tree_map[folder_key]["file_count"] += 1
        tree_map[folder_key]["total_bytes"] += item.get("file_size", 0)
        tree_map[folder_key]["items"].append({
            "source_path": item["source_path"],
            "file_name": item.get("file_name") or Path(item["source_path"]).name,
            "file_size": item.get("file_size", 0),
            "file_type": item.get("file_type", "OTHER"),
            "action": item["action"],
            "status": item["status"],
            "pair_group_id": item.get("pair_group_id"),
            "pair_role": item.get("pair_role"),
            "effective_device": item.get("effective_device"),
            "custom_event": item.get("custom_event"),
            "is_excluded": item.get("is_excluded", False),
            "duplicate_reason": item.get("duplicate_reason"),
            "conflict_reason": item.get("conflict_reason"),
            "error": item.get("error"),
            "shot_time": item.get("shot_time").isoformat() if hasattr(item.get("shot_time"), "isoformat") else str(item.get("shot_time") or ""),
            "target_path": item.get("target_path"),
            "relative_target_path": item.get("relative_target_path")
        })

    target_tree = [
        v for _, v in sorted(
            tree_map.items(),
            key=lambda x: (x[1]["is_excluded_group"], not x[1]["is_error_group"], x[0])
        )
    ]

    return {
        "stats": stats,
        "items": planned_items,
        "unrecognized_files": unrecognized_files[:100],
        "daily_breakdown": daily_breakdown,
        "target_tree": target_tree,
        "date_events": date_events or {},
        "item_overrides": item_overrides or {},
        "source_dir": src_abs,
        "target_dir": tgt_abs,
        "template": template,
        "event_name": event_name,
        "device_override": device_override
    }
