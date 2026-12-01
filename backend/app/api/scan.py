import uuid
import threading
from datetime import datetime
from pathlib import Path
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, Dict, Any
from ..config import DEFAULT_PATH_TEMPLATE
from ..services.planner import plan_intake_batch
from ..database import get_db

router = APIRouter(prefix="/api/scan", tags=["scan"])

_SCAN_LOCK = threading.Lock()
_SCAN_PROGRESS: Dict[str, Any] = {
    "is_scanning": False,
    "processed": 0,
    "total": 0,
    "current_file": "",
    "percent": 0,
    "message": "空闲"
}


def is_scan_active() -> bool:
    return bool(_SCAN_PROGRESS.get("is_scanning", False))


class ScanRequest(BaseModel):
    source_dir: str
    target_dir: str
    template: Optional[str] = DEFAULT_PATH_TEMPLATE
    event_name: Optional[str] = None
    device_override: Optional[str] = None
    date_events: Optional[Dict[str, str]] = None
    item_overrides: Optional[Dict[str, Dict[str, Any]]] = None
    batch_id: Optional[str] = None


@router.get("/progress")
async def get_scan_progress() -> Dict[str, Any]:
    """实时返回正在进行的存储卡扫描与元数据规划进度"""
    return dict(_SCAN_PROGRESS)


@router.post("")
def scan_and_plan(req: ScanRequest) -> Dict[str, Any]:
    """
    扫描素材源并生成无破坏的入库预览计划（互斥保护防并发踩踏 + executemany 极速批量写库）。
    """
    if not req.source_dir.strip() or not req.target_dir.strip():
        raise HTTPException(status_code=400, detail="源目录与目标目录均不能为空")

    if not _SCAN_LOCK.acquire(timeout=30.0):
        raise HTTPException(status_code=429, detail="正在执行上一次扫描规划，请稍候")

    try:
        _SCAN_PROGRESS.update({
            "is_scanning": True,
            "processed": 0,
            "total": 0,
            "current_file": "",
            "percent": 5,
            "message": "正在遍历源目录文件树..."
        })

        def _on_progress(done: int, total: int, fname: str):
            pct = 10 + int((done / max(1, total)) * 82)
            _SCAN_PROGRESS.update({
                "is_scanning": True,
                "processed": done,
                "total": total,
                "current_file": fname,
                "percent": min(95, pct),
                "message": f"正在提取元数据与源指纹 ({done}/{total}): {fname}"
            })

        try:
            plan_result = plan_intake_batch(
                source_dir=req.source_dir,
                target_dir=req.target_dir,
                template=req.template or DEFAULT_PATH_TEMPLATE,
                event_name=req.event_name,
                device_override=req.device_override,
                date_events=req.date_events,
                item_overrides=req.item_overrides,
                progress_callback=_on_progress
            )
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"扫描失败: {str(e)}")

        _SCAN_PROGRESS.update({
            "percent": 97,
            "message": "正在生成归档计划并写入本地批次账本..."
        })

        batch_id = req.batch_id or f"batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        stats = plan_result["stats"]
        now_str = datetime.now().isoformat()

        with get_db() as conn:
            cursor = conn.cursor()
            # 检查该批次是否正在拷贝中（禁止篡改运行中批次）
            existing = cursor.execute("SELECT status FROM batches WHERE id = ?", (batch_id,)).fetchone()
            if existing and existing["status"] in ("IN_PROGRESS", "VERIFYING"):
                raise HTTPException(status_code=409, detail="该批次正在传输执行中，无法覆盖规划")

            cursor.execute("DELETE FROM batch_items WHERE batch_id = ?", (batch_id,))

            cursor.execute("""
                INSERT INTO batches (
                    id, created_at, source_dir, target_dir, rule_template,
                    event_name, device_override, status, safe_to_format,
                    total_files, success_count, fail_count, skip_count,
                    excluded_count, unrecognized_count,
                    total_bytes, copied_bytes, error_summary, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source_dir = excluded.source_dir,
                    target_dir = excluded.target_dir,
                    rule_template = excluded.rule_template,
                    event_name = excluded.event_name,
                    device_override = excluded.device_override,
                    status = 'PLANNING',
                    safe_to_format = 0,
                    total_files = excluded.total_files,
                    success_count = 0,
                    fail_count = 0,
                    skip_count = excluded.skip_count,
                    excluded_count = excluded.excluded_count,
                    unrecognized_count = excluded.unrecognized_count,
                    total_bytes = excluded.total_bytes,
                    copied_bytes = 0,
                    error_summary = NULL,
                    completed_at = NULL
            """, (
                batch_id,
                now_str,
                plan_result["source_dir"],
                plan_result["target_dir"],
                plan_result["template"],
                plan_result["event_name"],
                plan_result["device_override"],
                "PLANNING",
                0,
                stats["total_files"],
                0,
                0,
                stats["skip_duplicate_count"],
                stats.get("excluded_count", 0),
                stats.get("unrecognized_count", 0),
                stats["total_bytes"],
                0,
                None,
                None
            ))

            rows_to_insert = [
                (
                    batch_id,
                    item.get("file_name") or Path(item["source_path"]).name,
                    item["source_path"],
                    item["target_path"],
                    item.get("relative_target_path", ""),
                    item.get("file_hash"),
                    item.get("file_size", 0),
                    item.get("shot_time").isoformat() if hasattr(item.get("shot_time"), "isoformat") else item.get("shot_time"),
                    item.get("make"),
                    item.get("effective_device") or item.get("model"),
                    item.get("file_type"),
                    item["action"],
                    item.get("pair_group_id"),
                    item.get("pair_role"),
                    item["status"],
                    item.get("file_hash"),
                    item.get("error"),
                    now_str
                )
                for item in plan_result["items"]
            ]

            if rows_to_insert:
                cursor.executemany("""
                    INSERT INTO batch_items (
                        batch_id, file_name, source_path, target_path, relative_target_path,
                        file_hash, file_size, shot_time, camera_make, camera_model,
                        file_type, action, pair_group_id, pair_role, status,
                        source_hash, error_message, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, rows_to_insert)

        plan_result["batch_id"] = batch_id
        _SCAN_PROGRESS.update({
            "is_scanning": False,
            "percent": 100,
            "message": "扫描规划完成"
        })
        return plan_result
    finally:
        _SCAN_PROGRESS["is_scanning"] = False
        _SCAN_LOCK.release()
