import os
import re
import uuid
import shutil
import psutil
from pathlib import Path
from typing import List, Dict, Any


_ILLEGAL_PART_CHARS = re.compile(r'[<>"|?*:\x00-\x1f]')


def get_available_drives() -> List[Dict[str, Any]]:
    """获取系统中所有可用驱动器及移动存储介质信息（包含本地磁盘、移动介质与网络映射盘/NAS）"""
    drives = []
    seen_mounts = set()

    try:
        partitions = psutil.disk_partitions(all=True)
    except Exception:
        partitions = []

    for p in partitions:
        mp = p.mountpoint
        if os.name == "nt" and len(mp) == 2 and mp[1] == ":":
            mp = mp + "\\"

        norm_key = mp.lower().rstrip("\\")
        if norm_key in seen_mounts:
            continue

        try:
            usage = psutil.disk_usage(p.mountpoint)
            opts_lower = p.opts.lower()
            is_removable = "removable" in opts_lower or "cdrom" in opts_lower
            is_remote = "remote" in opts_lower

            drives.append({
                "device": p.device,
                "mountpoint": mp,
                "fstype": p.fstype,
                "opts": p.opts,
                "is_removable": is_removable,
                "is_remote": is_remote,
                "total_bytes": usage.total,
                "free_bytes": usage.free,
                "used_bytes": usage.used,
                "percent": usage.percent
            })
            seen_mounts.add(norm_key)
        except (PermissionError, OSError):
            continue

    # Windows 平台补充特定凭据挂载的网络映射盘 (如 N:\)
    if os.name == "nt":
        try:
            import ctypes
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                if bitmask & 1:
                    drive_letter = f"{letter}:\\"
                    norm_key = f"{letter}:".lower()
                    if norm_key not in seen_mounts:
                        dtype = ctypes.windll.kernel32.GetDriveTypeW(drive_letter)
                        # DRIVE_REMOVABLE = 2, DRIVE_FIXED = 3, DRIVE_REMOTE = 4
                        if dtype in (2, 3, 4):
                            try:
                                total, used, free = shutil.disk_usage(drive_letter)
                                percent = round((used / total) * 100, 1) if total > 0 else 0.0
                                drives.append({
                                    "device": drive_letter,
                                    "mountpoint": drive_letter,
                                    "fstype": "SMB/NAS" if dtype == 4 else "NTFS/exFAT",
                                    "opts": "rw,remote" if dtype == 4 else ("rw,removable" if dtype == 2 else "rw,fixed"),
                                    "is_removable": dtype == 2,
                                    "is_remote": dtype == 4,
                                    "total_bytes": total,
                                    "free_bytes": free,
                                    "used_bytes": used,
                                    "percent": percent
                                })
                                seen_mounts.add(norm_key)
                            except Exception:
                                pass
                bitmask >>= 1
        except Exception:
            pass

    drives.sort(key=lambda x: x["mountpoint"].lower())
    return drives


def _has_illegal_path_chars(p: Path) -> bool:
    parts = p.parts
    if not parts:
        return True
    # 第一段可能是驱动器盘符 (如 'N:\\') 或 UNC 共享头 ('\\\\nas.example\\NAS\\')
    start_idx = 1 if (p.drive or p.anchor) else 0
    for part in parts[start_idx:]:
        if _ILLEGAL_PART_CHARS.search(part):
            return True
    return False


def test_directory_writable(dir_path: str) -> Dict[str, Any]:
    """
    无副作用地检查指定目录（或其最近已存在的上级目录）是否可读写及磁盘剩余空间。
    核心安全原则：绝不在探测阶段调用 mkdir 创建尚不存在的目录，彻底杜绝用户打字时在磁盘上生成半截空文件夹！
    """
    cleaned = (dir_path or "").strip()
    if not cleaned:
        return {
            "exists": False,
            "will_create": False,
            "writable": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "error": "路径不能为空"
        }

    p = Path(cleaned)
    if _has_illegal_path_chars(p):
        return {
            "exists": False,
            "will_create": False,
            "writable": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "error": "路径包含非法字符"
        }

    try:
        already_exists = p.exists()
        if already_exists and not p.is_dir():
            return {
                "exists": True,
                "will_create": False,
                "writable": False,
                "total_bytes": 0,
                "free_bytes": 0,
                "error": "该路径指向的是文件而非文件夹"
            }

        # 若目标目录已存在，直接探测它；若尚不存在，向上寻找第一个已存在的父目录进行无副作用权限与容量探测
        probe_dir = p if already_exists else None
        if probe_dir is None:
            for parent in p.parents:
                if parent.exists():
                    if parent.is_dir():
                        probe_dir = parent
                        break
                    else:
                        return {
                            "exists": False,
                            "will_create": False,
                            "writable": False,
                            "total_bytes": 0,
                            "free_bytes": 0,
                            "error": f"上级路径不是有效文件夹: {parent}"
                        }

        if probe_dir is None:
            return {
                "exists": False,
                "will_create": False,
                "writable": False,
                "total_bytes": 0,
                "free_bytes": 0,
                "error": "目标所在驱动器或网络盘不存在/未连接"
            }

        probe_file = probe_dir / f".cam2nas_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}.tmp"
        try:
            with open(probe_file, "wb") as f:
                f.write(b"ok")
        finally:
            try:
                probe_file.unlink(missing_ok=True)
            except OSError:
                pass

        usage = shutil.disk_usage(str(probe_dir))
        return {
            "exists": already_exists,
            "will_create": not already_exists,
            "writable": True,
            "total_bytes": usage.total,
            "free_bytes": usage.free,
            "error": None
        }
    except Exception as e:
        err_str = str(e)
        return {
            "exists": False,
            "will_create": False,
            "writable": False,
            "total_bytes": 0,
            "free_bytes": 0,
            "error": err_str
        }
