import json
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Dict
from ..database import get_db, get_readonly_db
from ..config import (
    DEFAULT_PATH_TEMPLATE,
    DEFAULT_ARCHIVE_TARGET_DIR,
    DEFAULT_DEDUP_TARGET_DIR,
    DEFAULT_TRANSFER_TARGET_DIR,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingUpdateRequest(BaseModel):
    key: str
    value: str


class BatchSettingsUpdateRequest(BaseModel):
    settings: Dict[str, str]


@router.get("")
def get_all_settings():
    """获取所有配置项（若用户尚未自定义，返回包含常用预设路径的合理默认值）"""
    defaults = {
        "default_template": DEFAULT_PATH_TEMPLATE,
        "default_source_dir": "",
        "default_target_dir": DEFAULT_ARCHIVE_TARGET_DIR,
        "default_dedup_dirs": "[]",
        "default_transfer_target_dir": DEFAULT_TRANSFER_TARGET_DIR,
        "hash_algorithm": "blake2b",
        "theme_mode": "system",
    }
    with get_readonly_db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for r in rows:
            defaults[r["key"]] = r["value"]
    return defaults


@router.post("")
def update_setting(req: SettingUpdateRequest):
    """保存或更新单个配置项"""
    with get_db() as conn:
        conn.execute("""
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (req.key, req.value))
    return {"status": "ok", "key": req.key, "value": req.value}


@router.post("/batch")
def update_settings_batch(req: BatchSettingsUpdateRequest):
    """原子批量保存多个系统配置项"""
    with get_db() as conn:
        conn.executemany("""
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, list(req.settings.items()))
    return {"status": "ok", "updated_keys": list(req.settings.keys())}
