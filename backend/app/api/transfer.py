import asyncio
import threading
import json
import uuid
from collections import OrderedDict
from datetime import datetime
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import Dict, Any, List, Optional
from ..services.direct_transfer import DirectTransferPlanner, DirectTransferPipeline
from ..database import get_db, get_readonly_db

router = APIRouter(prefix="/api/transfer", tags=["transfer"])

_TRANSFER_LOCK = threading.Lock()
PLANS_CACHE: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
ACTIVE_TRANSFERS: Dict[str, DirectTransferPipeline] = {}
LATEST_TRANSFER_STATUS: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
CANCELLATION_FLAGS: "OrderedDict[str, bool]" = OrderedDict()
_MAX_PLAN_CACHE = 25
_MAX_STATUS_CACHE = 100


def _set_transfer_status(task_id: str, state: Dict[str, Any]) -> None:
    LATEST_TRANSFER_STATUS[task_id] = state
    LATEST_TRANSFER_STATUS.move_to_end(task_id)
    while len(LATEST_TRANSFER_STATUS) > _MAX_STATUS_CACHE:
        LATEST_TRANSFER_STATUS.popitem(last=False)


def has_active_transfer() -> bool:
    """检查当前是否有运行中的通用文件直传任务"""
    return len(ACTIVE_TRANSFERS) > 0


class AnalyzeTransferRequest(BaseModel):
    sources: List[str]
    target_dir: str
    conflict_mode: str = "SKIP_IDENTICAL"  # SKIP_IDENTICAL, OVERWRITE, RENAME
    preserve_structure: bool = True


class StartTransferRequest(BaseModel):
    plan_id: Optional[str] = None
    items: Optional[List[Dict[str, Any]]] = None
    target_dir: Optional[str] = None
    conflict_mode: str = "SKIP_IDENTICAL"
    preserve_structure: bool = True


def _persist_transfer_snapshot(task_id: str, snapshot: Dict[str, Any]) -> None:
    with get_db() as conn:
        conn.execute("""
            UPDATE transfer_tasks
            SET status = ?,
                success_count = ?,
                skip_count = ?,
                conflict_count = ?,
                fail_count = ?,
                copied_bytes = ?,
                summary_verdict = COALESCE(?, summary_verdict),
                items_json = ?,
                errors_json = ?,
                completed_at = ?
            WHERE id = ?
        """, (
            snapshot.get("status", "IN_PROGRESS"),
            snapshot.get("success_count", 0),
            snapshot.get("skip_count", 0),
            snapshot.get("conflict_count", 0),
            snapshot.get("fail_count", 0),
            snapshot.get("copied_bytes", 0),
            snapshot.get("summary_verdict"),
            json.dumps(snapshot.get("items", []), ensure_ascii=False),
            json.dumps(snapshot.get("errors", []), ensure_ascii=False),
            snapshot.get("completed_at"),
            task_id,
        ))


def run_transfer_worker(task_id: str, pipeline: DirectTransferPipeline):
    """后台工作线程执行直传任务（全程实时同步进度并持久化至 SQLite）"""
    def on_progress(state: Dict[str, Any]):
        _set_transfer_status(task_id, state)

    def on_persist(snapshot: Dict[str, Any]):
        _persist_transfer_snapshot(task_id, snapshot)

    try:
        res = pipeline.execute(progress_callback=on_progress, state_persist_callback=on_persist)
        _set_transfer_status(task_id, {
            "task_id": task_id,
            "phase": "FINISHED",
            "final_result": res,
            "status": res["status"]
        })
    except Exception as e:
        err_str = str(e)
        fallback_res = {
            "task_id": task_id,
            "status": "FAILED",
            "summary_verdict": f"传输过程发生未预期异常: {err_str}",
            "total_files": len(pipeline.items),
            "success_count": 0,
            "skip_count": 0,
            "conflict_count": 0,
            "fail_count": 1,
            "copied_bytes": 0,
            "total_bytes": 0,
            "duration_seconds": 0,
            "average_speed_mb": 0,
            "errors": [err_str],
            "items": pipeline.items,
            "completed_at": datetime.now().isoformat()
        }
        try:
            _persist_transfer_snapshot(task_id, fallback_res)
        except Exception:
            pass
        _set_transfer_status(task_id, {
            "task_id": task_id,
            "phase": "ERROR",
            "error": err_str,
            "final_result": fallback_res,
            "status": "FAILED"
        })
    finally:
        with _TRANSFER_LOCK:
            ACTIVE_TRANSFERS.pop(task_id, None)


@router.post("/analyze")
def analyze_transfer(req: AnalyzeTransferRequest):
    """预检与规划待传输文件清单（有界缓存 + 数据库持久化备案）"""
    try:
        planner = DirectTransferPlanner(
            sources=req.sources,
            target_dir=req.target_dir,
            conflict_mode=req.conflict_mode,
            preserve_structure=req.preserve_structure
        )
        plan_result = planner.plan()
        plan_id = plan_result["plan_id"]

        with _TRANSFER_LOCK:
            PLANS_CACHE[plan_id] = plan_result
            PLANS_CACHE.move_to_end(plan_id)
            while len(PLANS_CACHE) > _MAX_PLAN_CACHE:
                PLANS_CACHE.popitem(last=False)

        with get_db() as conn:
            conn.execute("""
                INSERT OR REPLACE INTO transfer_tasks (
                    id, created_at, target_dir, conflict_mode, preserve_structure,
                    status, total_files, total_bytes, items_json, errors_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                plan_id,
                plan_result["created_at"],
                plan_result["target_dir"],
                plan_result["conflict_mode"],
                1 if plan_result["preserve_structure"] else 0,
                "PLANNED",
                plan_result["total_files"],
                plan_result["copy_bytes"],
                json.dumps(plan_result["items"], ensure_ascii=False),
                "[]"
            ))

        return plan_result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


def _launch_transfer_task(
    task_id: str,
    items: List[Dict[str, Any]],
    target_dir: str,
    conflict_mode: str = "SKIP_IDENTICAL",
    preserve_structure: bool = True,
) -> Dict[str, Any]:
    total_bytes = sum(
        int(it.get("file_size", 0))
        for it in items
        if it.get("action") not in ("SKIP_IDENTICAL", "ERROR")
    )
    now_str = datetime.now().isoformat()

    with _TRANSFER_LOCK:
        if task_id in ACTIVE_TRANSFERS:
            raise HTTPException(status_code=400, detail="该直传任务已在运行中")

        CANCELLATION_FLAGS[task_id] = False
        while len(CANCELLATION_FLAGS) > _MAX_STATUS_CACHE:
            CANCELLATION_FLAGS.popitem(last=False)

        def is_cancelled():
            return CANCELLATION_FLAGS.get(task_id, False)

        pipeline = DirectTransferPipeline(task_id=task_id, items=items, cancel_check=is_cancelled)
        ACTIVE_TRANSFERS[task_id] = pipeline

        _set_transfer_status(task_id, {
            "task_id": task_id,
            "phase": "STARTING",
            "current_index": 0,
            "total_files": len(items),
            "current_file": "正在初始化双缓冲流通道...",
            "copied_bytes": 0,
            "total_bytes": total_bytes,
            "speed_mb": 0.0,
            "success_count": 0,
            "fail_count": 0,
            "skip_count": 0,
            "status": "IN_PROGRESS"
        })

    with get_db() as conn:
        conn.execute("""
            INSERT INTO transfer_tasks (
                id, created_at, target_dir, conflict_mode, preserve_structure,
                status, total_files, total_bytes, items_json, errors_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status = 'IN_PROGRESS',
                total_files = excluded.total_files,
                total_bytes = excluded.total_bytes,
                items_json = excluded.items_json
        """, (
            task_id,
            now_str,
            target_dir,
            conflict_mode,
            1 if preserve_structure else 0,
            "IN_PROGRESS",
            len(items),
            total_bytes,
            json.dumps(items, ensure_ascii=False),
            "[]"
        ))

    t = threading.Thread(target=run_transfer_worker, args=(task_id, pipeline), daemon=True)
    t.start()
    return {"status": "started", "task_id": task_id}


@router.post("/start")
def start_transfer(req: StartTransferRequest):
    """启动直传任务"""
    items = req.items
    target_dir = req.target_dir or ""
    conflict_mode = req.conflict_mode
    preserve_structure = req.preserve_structure

    if not items and req.plan_id:
        if req.plan_id in PLANS_CACHE:
            plan = PLANS_CACHE[req.plan_id]
            items = plan["items"]
            target_dir = plan["target_dir"]
            conflict_mode = plan["conflict_mode"]
            preserve_structure = plan["preserve_structure"]
        else:
            with get_readonly_db() as conn:
                row = conn.execute("SELECT * FROM transfer_tasks WHERE id = ?", (req.plan_id,)).fetchone()
                if row:
                    items = json.loads(row["items_json"] or "[]")
                    target_dir = row["target_dir"]
                    conflict_mode = row["conflict_mode"]
                    preserve_structure = bool(row["preserve_structure"])

    if not items:
        raise HTTPException(status_code=400, detail="未提供有效的文件传输规划清单")

    task_id = req.plan_id or f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    if not target_dir and items:
        target_dir = str(items[0].get("target_path", ""))

    return _launch_transfer_task(task_id, items, target_dir, conflict_mode, preserve_structure)


@router.post("/resume/{task_id}")
def resume_transfer(task_id: str):
    """断网或重启软件后，从数据库载入未完成的直传任务并一键断点续传"""
    with get_readonly_db() as conn:
        row = conn.execute("SELECT * FROM transfer_tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到该直传任务记录")
        if row["status"] == "COMPLETED":
            raise HTTPException(status_code=400, detail="该直传任务已全部完成，无需重复恢复")
        items = json.loads(row["items_json"] or "[]")
        if not items:
            raise HTTPException(status_code=400, detail="任务明细为空，请重新规划")

    return _launch_transfer_task(
        task_id=task_id,
        items=items,
        target_dir=row["target_dir"],
        conflict_mode=row["conflict_mode"],
        preserve_structure=bool(row["preserve_structure"])
    )


@router.get("/history")
def list_transfer_history(limit: int = 20):
    """查询最近的通用直传任务记录（支持重启后查看与恢复未完成任务）"""
    with get_readonly_db() as conn:
        rows = conn.execute("""
            SELECT id, created_at, target_dir, conflict_mode, preserve_structure,
                   status, total_files, success_count, skip_count, conflict_count,
                   fail_count, total_bytes, copied_bytes, summary_verdict, completed_at
            FROM transfer_tasks
            WHERE status != 'PLANNED'
            ORDER BY created_at DESC
            LIMIT ?
        """, (limit,)).fetchall()
        return {"tasks": [dict(r) for r in rows]}


def _load_transfer_status_from_db(task_id: str) -> Optional[Dict[str, Any]]:
    with get_readonly_db() as conn:
        row = conn.execute("SELECT * FROM transfer_tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            return None
        r = dict(row)
        items = json.loads(r.get("items_json") or "[]")
        errors = json.loads(r.get("errors_json") or "[]")
        terminal = r["status"] in ("COMPLETED", "FAILED", "PARTIAL_FAILURE", "INTERRUPTED")
        return {
            "task_id": task_id,
            "phase": "FINISHED" if terminal else r["status"],
            "status": r["status"],
            "final_result": {
                "task_id": task_id,
                "status": r["status"],
                "summary_verdict": r.get("summary_verdict") or "",
                "total_files": r["total_files"],
                "success_count": r["success_count"],
                "skip_count": r["skip_count"],
                "conflict_count": r["conflict_count"],
                "fail_count": r["fail_count"],
                "copied_bytes": r["copied_bytes"],
                "total_bytes": r["total_bytes"],
                "duration_seconds": 0,
                "average_speed_mb": 0,
                "errors": errors,
                "items": items,
                "completed_at": r.get("completed_at"),
            }
        }


@router.get("/status/{task_id}")
def get_transfer_status(task_id: str):
    """获取任务实时进度（优先内存，兜底持久化数据库）"""
    if task_id in LATEST_TRANSFER_STATUS:
        return LATEST_TRANSFER_STATUS[task_id]

    db_state = _load_transfer_status_from_db(task_id)
    if db_state:
        return db_state
    raise HTTPException(status_code=404, detail="未找到该传输任务状态")


@router.post("/cancel/{task_id}")
def cancel_transfer(task_id: str):
    """安全中止传输"""
    with _TRANSFER_LOCK:
        CANCELLATION_FLAGS[task_id] = True
        in_mem = task_id in ACTIVE_TRANSFERS
        if in_mem:
            ACTIVE_TRANSFERS[task_id].is_cancelled = True
        if task_id in LATEST_TRANSFER_STATUS:
            LATEST_TRANSFER_STATUS[task_id]["phase"] = "CANCELLING"

    if not in_mem:
        with get_db() as conn:
            conn.execute(
                "UPDATE transfer_tasks SET status = 'INTERRUPTED' WHERE id = ? AND status = 'IN_PROGRESS'",
                (task_id,)
            )
    return {"status": "cancelling", "task_id": task_id}


@router.get("/events/{task_id}")
async def transfer_events(task_id: str):
    """非阻塞 SSE 实时推送直传事件流（防未知 ID 无限死循环）"""
    async def event_generator():
        last_dump = ""
        idle_checks = 0
        while True:
            state = LATEST_TRANSFER_STATUS.get(task_id)
            if state:
                idle_checks = 0
                cur_dump = json.dumps(state, ensure_ascii=False)
                if cur_dump != last_dump:
                    yield f"data: {cur_dump}\n\n"
                    last_dump = cur_dump
                if state.get("phase") in ("FINISHED", "ERROR"):
                    break
            else:
                db_state = await asyncio.to_thread(_load_transfer_status_from_db, task_id)
                if not db_state:
                    yield f"data: {json.dumps({'task_id': task_id, 'phase': 'ERROR', 'error': '任务不存在'}, ensure_ascii=False)}\n\n"
                    break
                if db_state["phase"] == "FINISHED":
                    yield f"data: {json.dumps(db_state, ensure_ascii=False)}\n\n"
                    break
                idle_checks += 1
                if idle_checks > 20 and task_id not in ACTIVE_TRANSFERS:
                    yield f"data: {json.dumps(db_state, ensure_ascii=False)}\n\n"
                    break
            await asyncio.sleep(0.35)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )
