import asyncio
import threading
import json
from collections import OrderedDict
from datetime import datetime
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Dict, Any, Optional
from ..services.pipeline import IntakePipeline
from ..database import get_db, get_readonly_db

router = APIRouter(prefix="/api/intake", tags=["intake"])

_INTAKE_LOCK = threading.Lock()
ACTIVE_PIPELINES: Dict[str, IntakePipeline] = {}
LATEST_STATUS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
CANCELLATION_FLAGS: "OrderedDict[str, bool]" = OrderedDict()
_MAX_STATUS_HISTORY = 100


def _set_status(batch_id: str, payload: Dict[str, Any]) -> None:
    LATEST_STATUS[batch_id] = payload
    LATEST_STATUS.move_to_end(batch_id)
    while len(LATEST_STATUS) > _MAX_STATUS_HISTORY:
        LATEST_STATUS.popitem(last=False)


def has_active_intake() -> bool:
    """检查当前是否有活跃执行中的入库管线"""
    return len(ACTIVE_PIPELINES) > 0


class StartIntakeRequest(BaseModel):
    batch_id: str


def run_intake_worker(batch_id: str, pipeline: IntakePipeline):
    """后台工作线程执行安全入库"""
    def on_progress(state: Dict[str, Any]):
        _set_status(batch_id, state)

    try:
        res = pipeline.execute(progress_callback=on_progress)
        _set_status(batch_id, {
            "batch_id": batch_id,
            "phase": "FINISHED",
            "final_result": res
        })
    except Exception as e:
        err_str = str(e)
        _set_status(batch_id, {
            "batch_id": batch_id,
            "phase": "ERROR",
            "error": err_str,
            "final_result": {
                "batch_id": batch_id,
                "status": "FAILED",
                "safe_to_format": False,
                "total_files": 0,
                "success_count": 0,
                "fail_count": 1,
                "skip_count": 0,
                "excluded_count": 0,
                "unrecognized_count": 0,
                "copied_bytes": 0,
                "errors": [err_str],
                "completed_at": datetime.now().isoformat(),
            }
        })
    finally:
        with _INTAKE_LOCK:
            ACTIVE_PIPELINES.pop(batch_id, None)


@router.post("/start")
def start_intake(req: StartIntakeRequest):
    """启动或断点恢复批次入库与后置对账流程（原子互斥防并发重入）"""
    batch_id = req.batch_id

    with get_readonly_db() as conn:
        row = conn.execute(
            "SELECT id, status, total_files, total_bytes FROM batches WHERE id = ?",
            (batch_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到该批次")

    with _INTAKE_LOCK:
        if batch_id in ACTIVE_PIPELINES:
            raise HTTPException(status_code=400, detail="该批次正在运行中")

        CANCELLATION_FLAGS[batch_id] = False
        while len(CANCELLATION_FLAGS) > _MAX_STATUS_HISTORY:
            CANCELLATION_FLAGS.popitem(last=False)

        def is_cancelled():
            return CANCELLATION_FLAGS.get(batch_id, False)

        pipeline = IntakePipeline(batch_id=batch_id, cancel_check=is_cancelled)
        ACTIVE_PIPELINES[batch_id] = pipeline

        _set_status(batch_id, {
            "batch_id": batch_id,
            "phase": "STARTING",
            "current_index": 0,
            "total_files": row["total_files"],
            "current_file": "正在准备流式传输管道...",
            "copied_bytes": 0,
            "total_bytes": row["total_bytes"],
            "speed_mb": 0.0,
            "success_count": 0,
            "fail_count": 0,
            "skip_count": 0
        })

    thread = threading.Thread(target=run_intake_worker, args=(batch_id, pipeline), daemon=True)
    thread.start()

    return {"status": "started", "batch_id": batch_id}


def _load_batch_status_from_db(batch_id: str) -> Optional[Dict[str, Any]]:
    with get_readonly_db() as conn:
        batch = conn.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            return None
        b = dict(batch)
        err_list = [line for line in (b.get("error_summary") or "").splitlines() if line.strip()]
        terminal = b["status"] in ("COMPLETED", "FAILED", "PARTIAL_FAILURE", "INTERRUPTED")
        return {
            "batch_id": batch_id,
            "phase": "FINISHED" if terminal else b["status"],
            "final_result": {
                "batch_id": batch_id,
                "status": b["status"],
                "safe_to_format": bool(b["safe_to_format"]),
                "total_files": b["total_files"],
                "success_count": b["success_count"],
                "fail_count": b["fail_count"],
                "skip_count": b["skip_count"],
                "excluded_count": b.get("excluded_count") or 0,
                "unrecognized_count": b.get("unrecognized_count") or 0,
                "copied_bytes": b["copied_bytes"],
                "completed_at": b["completed_at"],
                "error_summary": b["error_summary"],
                "errors": err_list,
            }
        }


@router.get("/status/{batch_id}")
def get_intake_status(batch_id: str):
    """获取当前批次实时传输与对账状态"""
    if batch_id in LATEST_STATUS:
        return LATEST_STATUS[batch_id]

    db_state = _load_batch_status_from_db(batch_id)
    if not db_state:
        raise HTTPException(status_code=404, detail="未找到该批次")
    return db_state


@router.post("/cancel/{batch_id}")
def cancel_intake(batch_id: str):
    """安全请求中止批次"""
    with _INTAKE_LOCK:
        CANCELLATION_FLAGS[batch_id] = True
        in_mem = batch_id in ACTIVE_PIPELINES
        if in_mem:
            ACTIVE_PIPELINES[batch_id].is_cancelled = True
        if batch_id in LATEST_STATUS:
            LATEST_STATUS[batch_id]["phase"] = "CANCELLING"

    if not in_mem:
        with get_db() as conn:
            conn.execute(
                "UPDATE batches SET status = 'INTERRUPTED', safe_to_format = 0 WHERE id = ? AND status IN ('IN_PROGRESS', 'VERIFYING')",
                (batch_id,)
            )

    return {"status": "cancelling", "batch_id": batch_id}


@router.get("/events/{batch_id}")
async def intake_events(batch_id: str):
    """非阻塞 SSE 实时事件流（杜绝主事件循环同步 SQLite 阻塞与无效 ID 死循环）"""
    async def event_generator():
        last_dump = ""
        idle_checks = 0
        while True:
            state = LATEST_STATUS.get(batch_id)
            if state:
                idle_checks = 0
                cur_dump = json.dumps(state, ensure_ascii=False)
                if cur_dump != last_dump:
                    yield f"data: {cur_dump}\n\n"
                    last_dump = cur_dump
                if state.get("phase") in ("FINISHED", "ERROR"):
                    break
            else:
                db_state = await asyncio.to_thread(_load_batch_status_from_db, batch_id)
                if not db_state:
                    yield f"data: {json.dumps({'batch_id': batch_id, 'phase': 'ERROR', 'error': '批次不存在'}, ensure_ascii=False)}\n\n"
                    break
                if db_state["phase"] == "FINISHED":
                    yield f"data: {json.dumps(db_state, ensure_ascii=False)}\n\n"
                    break
                idle_checks += 1
                if idle_checks > 20 and batch_id not in ACTIVE_PIPELINES:
                    yield f"data: {json.dumps(db_state, ensure_ascii=False)}\n\n"
                    break
            await asyncio.sleep(0.35)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
