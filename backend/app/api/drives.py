from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from ..services.drive_service import get_available_drives, test_directory_writable

router = APIRouter(prefix="/api/drives", tags=["drives"])


class WritableCheckRequest(BaseModel):
    path: str


@router.get("")
def list_drives():
    """获取所有可用磁盘及可移动设备（SD卡/移动硬盘/NAS映射盘）"""
    return get_available_drives()


@router.post("/check-writable")
def check_writable(req: WritableCheckRequest):
    """无副作用地测试指定目录的写入权限及可用剩余空间"""
    if not req.path or not req.path.strip():
        raise HTTPException(status_code=400, detail="路径不能为空")
    return test_directory_writable(req.path)
