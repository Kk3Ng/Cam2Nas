from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional
from ..services.lifecycle import lifecycle_manager

router = APIRouter(prefix="/api/system", tags=["system"])


class ShutdownRequest(BaseModel):
    force: bool = True


@router.get("/ping")
async def ping():
    """轻量异步探测服务是否在线（零 SQLite I/O，永不阻塞事件循环）"""
    return {
        "status": "ok",
        "app": "Cam2Nas",
        "is_busy": lifecycle_manager.is_busy(check_db=False)
    }


@router.post("/heartbeat")
async def heartbeat():
    """前端定期发送心跳包（纯内存操作，0ms 极速返回）"""
    lifecycle_manager.record_heartbeat()
    return {
        "status": "alive",
        "is_busy": lifecycle_manager.is_busy(check_db=False)
    }


@router.post("/shutdown")
def shutdown(req: Optional[ShutdownRequest] = None):
    """用户显式要求关闭整个服务（支持忙碌状态保护拦截）"""
    force = req.force if req is not None else True
    if not force and lifecycle_manager.is_busy(check_db=True):
        raise HTTPException(
            status_code=409,
            detail="当前仍有正在执行的传输或查重任务，请先暂停/等待完成，或确认强制退出。"
        )
    lifecycle_manager._do_shutdown()
    return {"status": "shutting_down"}
