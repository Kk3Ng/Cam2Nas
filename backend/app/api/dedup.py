import os
import json
import threading
from pathlib import Path
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel

from ..services.dedup_service import (
    scan_exact_duplicates,
    scan_similar_duplicates,
    quarantine_duplicates,
    restore_quarantined,
    generate_thumbnail_bytes,
    get_dedup_progress,
    is_dedup_running,
    request_cancel_dedup,
    get_dedup_cache_summary,
    load_dedup_cache,
    clear_dedup_cache,
    get_drive_or_share_root,
    QUARANTINE_DIR_NAME
)

router = APIRouter(prefix="/api/dedup", tags=["dedup"])


class DedupScanRequest(BaseModel):
    target_dir: Optional[str] = None
    target_dirs: Optional[List[str]] = None
    mode: str = "EXACT"  # "EXACT" or "SIMILAR"
    threshold: int = 4
    scan_all_files: bool = True


class DedupQuarantineRequest(BaseModel):
    target_dir: Optional[str] = None
    target_dirs: Optional[List[str]] = None
    items: List[Dict[str, Any]]


class DedupRestoreRequest(BaseModel):
    manifest_path: str


@router.post("/scan")
def start_dedup_scan(req: DedupScanRequest):
    """同步发起去重排查扫描（兼容自动化测试与轻量目录直接等待）"""
    dirs = req.target_dirs if req.target_dirs else ([req.target_dir] if req.target_dir else [])
    if not dirs:
        raise HTTPException(status_code=400, detail="请至少指定一个需要查重的比对目录")

    try:
        if req.mode.upper() == "SIMILAR":
            return scan_similar_duplicates(dirs, threshold=req.threshold)
        else:
            return scan_exact_duplicates(dirs, scan_all_files=req.scan_all_files)
    except RuntimeError as re_err:
        raise HTTPException(status_code=409, detail=str(re_err))
    except InterruptedError as ie:
        raise HTTPException(status_code=499, detail=str(ie))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"查重扫描失败: {str(e)}")


@router.post("/scan-async")
def start_dedup_scan_async(req: DedupScanRequest):
    """异步后台发起大体量相册查重扫描（立即返回，免除长时 HTTP 超时，支持随时中止）"""
    dirs = req.target_dirs if req.target_dirs else ([req.target_dir] if req.target_dir else [])
    if not dirs:
        raise HTTPException(status_code=400, detail="请至少指定一个需要查重的比对目录")

    if is_dedup_running():
        raise HTTPException(status_code=409, detail="已有查重巡检任务正在后台运行中")

    def _bg_worker():
        try:
            if req.mode.upper() == "SIMILAR":
                scan_similar_duplicates(dirs, threshold=req.threshold)
            else:
                scan_exact_duplicates(dirs, scan_all_files=req.scan_all_files)
        except Exception:
            pass

    t = threading.Thread(target=_bg_worker, daemon=True)
    t.start()
    return {"status": "started", "mode": req.mode.upper()}


@router.post("/cancel")
def cancel_dedup_scan():
    """请求安全中止正在后台运行的查重扫描"""
    request_cancel_dedup()
    return {"status": "cancelling"}


@router.get("/progress")
def get_current_dedup_progress():
    """获取当前查重/相似图排查的实时进度状态"""
    return get_dedup_progress()


@router.get("/cache")
def get_cached_scan_summary():
    """检查是否存在本地排查历史存档摘要"""
    return get_dedup_cache_summary()


@router.get("/cache/load")
def load_cached_scan_result():
    """完整载入本地排查历史存档报告"""
    result = load_dedup_cache()
    if not result:
        raise HTTPException(status_code=404, detail="未找到排查历史存档")
    return result


@router.delete("/cache")
def delete_cached_scan():
    """清理历史排查缓存"""
    success = clear_dedup_cache()
    return {"success": success}


@router.get("/preview")
def get_photo_preview(
    path: str = Query(..., description="媒体文件绝对路径"),
    size: str = Query("thumb", description="预览尺寸: thumb (360px) 或 large (1600px 高清检视)")
):
    """提供方向已转正的缩略图或全屏高清检视流（支持 JPG/PNG/HEIC/主流RAW/视频抽帧）"""
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    max_dim = (1600, 1600) if size == "large" else (360, 360)
    qual = 88 if size == "large" else 80
    thumb_data = generate_thumbnail_bytes(os.path.abspath(str(file_path)), max_size=max_dim, quality=qual)
    if not thumb_data:
        raise HTTPException(status_code=500, detail="无法解码该格式预览图")

    return Response(
        content=thumb_data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"}
    )


@router.post("/quarantine")
def execute_quarantine(req: DedupQuarantineRequest):
    """执行安全软隔离：将选中冗余文件平移至所在盘符隔离区"""
    dirs = req.target_dirs if req.target_dirs else ([req.target_dir] if req.target_dir else [])
    if not dirs:
        raise HTTPException(status_code=400, detail="请指定目标目录")
    if not req.items:
        raise HTTPException(status_code=400, detail="未选择任何需要隔离的文件")

    try:
        return quarantine_duplicates(dirs, req.items)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"执行隔离失败: {str(e)}")


@router.post("/restore")
def execute_restore(req: DedupRestoreRequest):
    """一键原路无损撤回还原"""
    manifest_path = Path(req.manifest_path)
    if not manifest_path.exists() or not manifest_path.is_file():
        raise HTTPException(status_code=400, detail=f"清单文件不存在: {req.manifest_path}")

    try:
        return restore_quarantined(req.manifest_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"还原撤销失败: {str(e)}")


@router.get("/quarantine-list")
def list_quarantine_batches(
    target_dir: Optional[str] = Query(None, description="目标相册根目录"),
    target_dirs: Optional[str] = Query(None, description="逗号分隔的多个相册根目录")
):
    """查询尚未还原的隔离区批次清单"""
    dirs = []
    if target_dirs and isinstance(target_dirs, str):
        dirs.extend([d.strip() for d in target_dirs.split(",") if d.strip()])
    if target_dir and isinstance(target_dir, str) and target_dir not in dirs:
        dirs.append(target_dir)

    if not dirs:
        return {"batches": []}

    batches = []
    seen_batch_ids = set()

    quarantine_search_roots = []
    for d in dirs:
        p = Path(d)
        drive_root = get_drive_or_share_root(p)
        quarantine_search_roots.append(drive_root / QUARANTINE_DIR_NAME)
        quarantine_search_roots.append(p / QUARANTINE_DIR_NAME)

    for q_root in quarantine_search_roots:
        if not q_root.exists():
            continue
        for r, _, files in os.walk(q_root):
            if "dedup_manifest.json" in files:
                m_path = Path(r) / "dedup_manifest.json"
                try:
                    with open(m_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if data.get("restored"):
                        continue
                    b_id = data.get("batch_id") or str(m_path)
                    if b_id in seen_batch_ids:
                        continue
                    seen_batch_ids.add(b_id)
                    batches.append({
                        "batch_id": data.get("batch_id"),
                        "manifest_path": os.path.abspath(str(m_path)),
                        "created_at": data.get("created_at"),
                        "total_quarantined": data.get("total_quarantined", 0),
                        "freed_bytes": data.get("freed_bytes", 0)
                    })
                except Exception:
                    continue

    batches.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"batches": batches}
