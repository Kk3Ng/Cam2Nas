import os
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Set, Tuple

# 应用基础数据目录
APP_DIR = Path(os.environ.get("CAM2NAS_DATA_DIR", Path.home() / ".cam2nas"))
APP_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = APP_DIR / "cam2nas.db"
RUNTIME_INFO_PATH = APP_DIR / "runtime.json"
LOGS_DIR = APP_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)
THUMB_CACHE_DIR = APP_DIR / "thumb_cache"
THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# 默认目录组织规则模板：方案 A（年份/日期区间_事件/原名，扁平化平铺，连续多天同名自动合并）
DEFAULT_PATH_TEMPLATE = "{YYYY}/{DateRange}_{Event}/{OriginalName}"

# 默认用户常用路径预设（可通过系统设置界面手动修改并持久化到 SQLite settings 表）
DEFAULT_ARCHIVE_TARGET_DIR = ""
DEFAULT_DEDUP_TARGET_DIR = ""
DEFAULT_TRANSFER_TARGET_DIR = ""

# 权威验证通过状态集合（统一前后端与导出报告判定标准）
VERIFIED_STATUSES: Tuple[str, ...] = (
    "VERIFIED",
    "VERIFIED_FULL_HASH",
    "VERIFIED_SAMPLE",
)

# 支持的格式分类（全面覆盖主流微单/单反/运动相机/无人机/电影机/录音笔及伴生文件）
IMAGE_EXTENSIONS: Set[str] = {
    ".jpg", ".jpeg", ".jpe", ".png", ".webp", ".heic", ".heif", ".hif",
    ".avif", ".tiff", ".tif", ".bmp", ".gif", ".psd", ".insp"
}

RAW_EXTENSIONS: Set[str] = {
    ".arw", ".srf", ".sr2",  # Sony
    ".cr2", ".cr3", ".crw",  # Canon
    ".nef", ".nrw",          # Nikon
    ".dng",                  # Adobe / DJI / Apple / Leica / Generic
    ".orf",                  # Olympus / OM System
    ".rw2", ".raw",          # Panasonic
    ".raf",                  # Fujifilm
    ".gpr",                  # GoPro
    ".pef",                  # Pentax
    ".3fr", ".fff",          # Hasselblad
    ".iiq",                  # Phase One
    ".rwl",                  # Leica
    ".x3f",                  # Sigma
}

VIDEO_EXTENSIONS: Set[str] = {
    ".mp4", ".mov", ".m4v",
    ".insv",                 # Insta360
    ".mts", ".m2ts", ".ts",  # Sony / Panasonic AVCHD
    ".crm",                  # Canon Cinema RAW Light
    ".braw",                 # Blackmagic RAW
    ".r3d",                  # RED
    ".3gp", ".avi", ".mkv", ".webm", ".mpg", ".mpeg", ".wmv", ".flv"
}

AUDIO_EXTENSIONS: Set[str] = {
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg"
}

SIDECAR_EXTENSIONS: Set[str] = {
    ".xmp", ".aae", ".srt", ".thm", ".lrv", ".ctg", ".xml"
}

ALL_SUPPORTED_EXTENSIONS: Set[str] = (
    IMAGE_EXTENSIONS | RAW_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | SIDECAR_EXTENSIONS
)

# 存储卡与操作系统底层维护垃圾黑名单目录集合 (严禁进入与扫描)
# 注意：绝不能屏蔽 PRIVATE / M4ROOT / CLIP / AVCHD / MP_ROOT 等索尼/松下相机视频目录！
IGNORED_DIR_NAMES: Set[str] = {
    "system volume information", "$recycle.bin", "recycled", "recycle",
    "lost.dir", "lost+found", ".trashes", ".spotlight-v100", ".fseventsd",
    ".temporaryitems", "__macosx", ".git", ".idea", "node_modules",
    "dji_log", "fly_log", "flight_log", "重复隔离区"
}

# 忽略的系统隐藏/临时碎文件精确名称
IGNORED_FILE_NAMES: Set[str] = {
    "thumbs.db", "desktop.ini", ".ds_store", "indexervolumeguid", "wpSettings.dat".lower()
}

# 哈希算法与流式 I/O 分块配置
DEFAULT_HASH_ALGO = "blake2b"
CHUNK_SIZE = 1024 * 1024 * 4  # 4MB 分块，适配现代 SSD 与千兆/2.5G NAS SMB 吞吐


_LOGGING_CONFIGURED = False

def setup_logging() -> logging.Logger:
    """配置全局结构化滚动日志，杜绝无控制台模式下 stdout/stderr 崩溃与日志无限膨胀"""
    global _LOGGING_CONFIGURED
    root_logger = logging.getLogger("cam2nas")
    if _LOGGING_CONFIGURED:
        return root_logger

    root_logger.setLevel(logging.INFO)
    log_file = LOGS_DIR / "cam2nas.log"
    try:
        handler = RotatingFileHandler(
            log_file, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)
    except Exception:
        pass

    _LOGGING_CONFIGURED = True
    return root_logger
