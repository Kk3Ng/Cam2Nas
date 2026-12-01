import os
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, Optional
from ..config import IMAGE_EXTENSIONS, RAW_EXTENSIONS, VIDEO_EXTENSIONS, AUDIO_EXTENSIONS, SIDECAR_EXTENSIONS

try:
    import exifread
except ImportError:
    exifread = None

try:
    from PIL import Image
except ImportError:
    Image = None

# 常见相机/无人机/运动相机型号美化映射
MODEL_MAPPINGS = {
    "ILCE-7M4": "Sony A7M4",
    "ILCE-7M3": "Sony A7M3",
    "ILCE-7RM5": "Sony A7R5",
    "ILCE-7RM4": "Sony A7R4",
    "ILCE-7CR": "Sony A7CR",
    "ILCE-7C": "Sony A7C",
    "ILCE-7CM2": "Sony A7C2",
    "ILCE-6700": "Sony A6700",
    "ZV-E10": "Sony ZV-E10",
    "ZV-E10M2": "Sony ZV-E10 II",
    "EOS R5": "Canon EOS R5",
    "EOS R6 Mark II": "Canon EOS R6 Mark II",
    "EOS R8": "Canon EOS R8",
    "NIKON Z 8": "Nikon Z8",
    "NIKON Z 6_3": "Nikon Z6 III",
    "FC3582": "DJI Mini 3 Pro",
    "FC8482": "DJI Mini 4 Pro",
    "FC3584": "DJI Mini 4 Pro",
    "FC3411": "DJI Air 3",
    "FC8282": "DJI Mavic 3 Pro",
}

DATE_PATTERNS = [
    # YYYYMMDD_HHMMSS 或 YYYY-MM-DD_HH-MM-SS
    re.compile(r"(?<!\d)(20\d{2})[-_.]?([01]\d)[-_.]?([0-3]\d)[-_ T]([0-2]\d)[-_.]?([0-5]\d)[-_.]?([0-5]\d)(?!\d)"),
    # YYYYMMDD
    re.compile(r"(?<!\d)(20\d{2})[-_.]?([01]\d)[-_.]?([0-3]\d)(?!\d)"),
]

# 严格带数字边界的毫秒/秒级 Unix 时间戳匹配（防止从 16 位长随机号中误截）
UNIX_TS_PATTERN = re.compile(r"(?<!\d)(1[4-8]\d{11}|1[4-8]\d{8})(?!\d)")

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _clean_exif_text(val: Any) -> Optional[str]:
    if val is None:
        return None
    cleaned = _CTRL_CHARS_RE.sub("", str(val)).strip()
    return cleaned or None


def parse_date_from_filename(filename: str) -> Optional[datetime]:
    """尝试从文件名中安全提取拍摄时间"""
    stem = os.path.splitext(filename)[0]
    for pattern in DATE_PATTERNS:
        match = pattern.search(stem)
        if match:
            groups = match.groups()
            try:
                if len(groups) == 6:
                    year, month, day, hour, minute, second = map(int, groups)
                    if 1995 <= year <= 2040:
                        return datetime(year, month, day, hour, minute, second)
                elif len(groups) == 3:
                    year, month, day = map(int, groups)
                    if 1995 <= year <= 2040:
                        return datetime(year, month, day, 12, 0, 0)
            except ValueError:
                continue

    ts_match = UNIX_TS_PATTERN.search(stem)
    if ts_match:
        ts_str = ts_match.group(1)
        try:
            ts_val = int(ts_str) / 1000.0 if len(ts_str) == 13 else float(ts_str)
            dt = datetime.fromtimestamp(ts_val)
            if 2005 <= dt.year <= 2038:
                return dt
        except Exception:
            pass

    return None


def parse_mp4_creation_time(file_path: str) -> Optional[datetime]:
    """
    安全从 MP4/MOV ISO-BMFF box 中解析 creation_time（防损坏文件负向 seek 死循环）。
    QuickTime 时间原点是 1904-01-01 00:00:00 UTC。
    """
    try:
        file_total_size = os.path.getsize(file_path)
        with open(file_path, "rb") as f:
            max_boxes = 64  # 防畸形文件无限 box 遍历
            boxes_checked = 0
            while boxes_checked < max_boxes:
                boxes_checked += 1
                header = f.read(8)
                if len(header) < 8:
                    break
                size, box_type = struct.unpack(">I4s", header)
                header_len = 8

                if size == 1:
                    ext_raw = f.read(8)
                    if len(ext_raw) < 8:
                        break
                    size = struct.unpack(">Q", ext_raw)[0]
                    header_len = 16
                elif size == 0:
                    size = file_total_size - (f.tell() - 8)

                payload_size = size - header_len
                # 关键防御：若损坏文件出现 payload_size < 0，立即终止防止负向 seek 死循环！
                if payload_size < 0:
                    break

                if box_type == b"moov":
                    # 读取 moov 头部最多 4MB 寻找 mvhd
                    moov_data = f.read(min(payload_size, 4 * 1024 * 1024))
                    idx = moov_data.find(b"mvhd")
                    if idx != -1 and idx + 12 <= len(moov_data):
                        version = moov_data[idx + 4]
                        ctime_int = 0
                        if version == 0 and idx + 12 <= len(moov_data):
                            ctime_int = struct.unpack(">I", moov_data[idx + 8: idx + 12])[0]
                        elif version == 1 and idx + 16 <= len(moov_data):
                            ctime_int = struct.unpack(">Q", moov_data[idx + 8: idx + 16])[0]

                        if ctime_int > 0:
                            unix_timestamp = ctime_int - 2082844800
                            if 0 < unix_timestamp < 4102444800:
                                fname = os.path.basename(file_path).upper()
                                raw_dt = datetime.fromtimestamp(unix_timestamp, tz=timezone.utc).replace(tzinfo=None)
                                if fname.startswith("MVI_"):
                                    return raw_dt

                                conv_dt = datetime.fromtimestamp(unix_timestamp, tz=timezone.utc).astimezone().replace(tzinfo=None)
                                try:
                                    mtime = datetime.fromtimestamp(os.path.getmtime(file_path))
                                    if abs((mtime - raw_dt).total_seconds()) < 7200 and abs((mtime - conv_dt).total_seconds()) >= 7200:
                                        return raw_dt
                                except Exception:
                                    pass
                                return conv_dt
                    break
                else:
                    if payload_size == 0:
                        continue
                    next_pos = f.tell() + payload_size
                    if next_pos >= file_total_size:
                        break
                    f.seek(next_pos, os.SEEK_SET)
    except Exception:
        pass
    return None


def extract_exif_data(file_path: str) -> Dict[str, Any]:
    """解析图片或 RAW 文件的 EXIF 元数据（清理空字节，最小化重复文件打开）"""
    data: Dict[str, Any] = {
        "shot_time": None,
        "make": None,
        "model": None
    }

    ext = os.path.splitext(file_path)[1].lower()

    # 1. 对于 RAW / TIFF / JPEG 优先使用轻量头解析的 exifread
    if exifread and ext not in {".heic", ".heif", ".hif", ".webp", ".png", ".avif"}:
        try:
            with open(file_path, "rb") as f:
                tags = exifread.process_file(f, stop_tag="DateTimeOriginal", details=False)
                for date_tag in ("EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"):
                    if date_tag in tags:
                        date_str = _clean_exif_text(tags[date_tag])
                        if date_str:
                            try:
                                data["shot_time"] = datetime.strptime(date_str[:19], "%Y:%m:%d %H:%M:%S")
                                break
                            except ValueError:
                                pass

                if "Image Make" in tags:
                    data["make"] = _clean_exif_text(tags["Image Make"])
                if "Image Model" in tags:
                    data["model"] = _clean_exif_text(tags["Image Model"])
        except Exception:
            pass

    # 2. 若仍缺失且非不支持的裸 RAW，使用 Pillow getexif 补充 (特别针对 HEIC / WEBP / CR3 等)
    if Image and (data["shot_time"] is None and ext in IMAGE_EXTENSIONS):
        try:
            with Image.open(file_path) as img:
                exif = img.getexif()
                if exif:
                    # 检查主 IFD 与 Exif 子 IFD (0x8769)
                    exif_sub = {}
                    try:
                        exif_sub = exif.get_ifd(0x8769) or {}
                    except Exception:
                        pass

                    for tag_id in (36867, 36868, 306):
                        val = exif_sub.get(tag_id) or exif.get(tag_id)
                        val_str = _clean_exif_text(val)
                        if val_str:
                            try:
                                data["shot_time"] = datetime.strptime(val_str[:19], "%Y:%m:%d %H:%M:%S")
                                break
                            except ValueError:
                                pass
                    if not data["make"] and 271 in exif:
                        data["make"] = _clean_exif_text(exif.get(271))
                    if not data["model"] and 272 in exif:
                        data["model"] = _clean_exif_text(exif.get(272))
        except Exception:
            pass

    return data


def extract_metadata(file_path: str, pre_stat: Optional[os.stat_result] = None) -> Dict[str, Any]:
    """
    通用多级回退元数据提取：
    确保无论何种文件，都能得到可信的时间戳、规范化设备名称和文件分类。
    """
    path = Path(file_path)
    ext = path.suffix.lower()
    stat = pre_stat or path.stat()
    file_size = stat.st_size
    mtime = datetime.fromtimestamp(stat.st_mtime)

    if ext in RAW_EXTENSIONS:
        file_type = "RAW"
    elif ext in IMAGE_EXTENSIONS:
        file_type = "IMAGE"
    elif ext in VIDEO_EXTENSIONS:
        file_type = "VIDEO"
    elif ext in SIDECAR_EXTENSIONS:
        file_type = "SIDECAR"
    elif ext in AUDIO_EXTENSIONS:
        file_type = "AUDIO"
    else:
        file_type = "OTHER"

    shot_time = None
    make = None
    model = None

    if file_type in ("IMAGE", "RAW"):
        exif_info = extract_exif_data(file_path)
        shot_time = exif_info.get("shot_time")
        make = exif_info.get("make")
        model = exif_info.get("model")

    elif file_type == "VIDEO":
        # 优先检查同名伴生文件 (.THM / .XMP / .XML - Sony M4ROOT 视频常带 M01.XML 元数据)
        for sidecar_ext in (".thm", ".THM", ".xmp", ".XMP"):
            sidecar_path = path.with_suffix(sidecar_ext)
            if sidecar_path.exists():
                sidecar_exif = extract_exif_data(str(sidecar_path))
                if sidecar_exif.get("shot_time"):
                    shot_time = sidecar_exif["shot_time"]
                if sidecar_exif.get("make"):
                    make = sidecar_exif["make"]
                if sidecar_exif.get("model"):
                    model = sidecar_exif["model"]
                if shot_time:
                    break

        if shot_time is None and ext in {".mp4", ".mov", ".m4v", ".3gp", ".insv"}:
            shot_time = parse_mp4_creation_time(file_path)

        fname_upper = path.name.upper()
        if not make:
            if "DJI" in fname_upper:
                make = "DJI"
                model = "DJI Device"
            elif fname_upper.startswith(("GX", "GH", "GOPR")):
                make = "GoPro"
                model = "GoPro Hero"
            elif ext in (".insv", ".insp") or fname_upper.startswith(("VID_", "LRV_")) and "_00_" in fname_upper or "PRO_VID" in fname_upper:
                make = "Insta360"
                model = "Insta360 Camera"
            elif "M4ROOT" in str(path).upper() or fname_upper.startswith("C0"):
                make = "Sony"
                model = "Sony Cinema/Alpha"

    if shot_time is None:
        shot_time = parse_date_from_filename(path.name)

    if shot_time is None:
        shot_time = mtime

    if model:
        if model in MODEL_MAPPINGS:
            model = MODEL_MAPPINGS[model]
        elif make and make.lower() not in model.lower():
            model = f"{make} {model}"
    elif make:
        model = make
    else:
        model = "UnknownDevice"

    return {
        "file_name": path.name,
        "file_ext": ext,
        "file_size": file_size,
        "file_type": file_type,
        "shot_time": shot_time,
        "make": make,
        "model": model,
        "mtime": mtime
    }
