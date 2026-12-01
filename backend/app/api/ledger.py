import csv
import io
import json
from pathlib import Path
from fastapi import APIRouter, HTTPException, Response
from ..config import VERIFIED_STATUSES
from ..database import get_db, get_readonly_db
from .intake import ACTIVE_PIPELINES, has_active_intake

router = APIRouter(prefix="/api/ledger", tags=["ledger"])


@router.get("/batches")
def list_batches(limit: int = 50, offset: int = 0):
    """获取所有历史导入批次"""
    with get_readonly_db() as conn:
        cursor = conn.cursor()
        rows = cursor.execute("""
            SELECT * FROM batches ORDER BY created_at DESC LIMIT ? OFFSET ?
        """, (limit, offset)).fetchall()

        total = cursor.execute("SELECT COUNT(*) as cnt FROM batches").fetchone()["cnt"]
        return {
            "total": total,
            "batches": [dict(r) for r in rows]
        }


@router.get("/batches/{batch_id}")
def get_batch_details(batch_id: str):
    """获取指定批次的完整元数据与所有文件对账清单"""
    with get_readonly_db() as conn:
        cursor = conn.cursor()
        batch_row = cursor.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch_row:
            raise HTTPException(status_code=404, detail="未找到该批次")

        items = cursor.execute("""
            SELECT * FROM batch_items WHERE batch_id = ? ORDER BY id ASC
        """, (batch_id,)).fetchall()

        items_list = []
        for itm in items:
            d = dict(itm)
            if not d.get("file_name") and d.get("source_path"):
                d["file_name"] = Path(d["source_path"]).name
            items_list.append(d)

        return {
            "batch": dict(batch_row),
            "items": items_list
        }


@router.get("/batches/{batch_id}/export")
def export_batch_report(batch_id: str, format: str = "json"):
    """导出批次对账审计证书报告 (JSON 或 CSV，准确区分全量哈希与多点抽检核验)"""
    with get_readonly_db() as conn:
        cursor = conn.cursor()
        batch = cursor.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise HTTPException(status_code=404, detail="批次不存在")

        items = cursor.execute("SELECT * FROM batch_items WHERE batch_id = ? ORDER BY id ASC", (batch_id,)).fetchall()

        batch_data = dict(batch)
        items_data = []
        for i in items:
            d = dict(i)
            if not d.get("file_name") and d.get("source_path"):
                d["file_name"] = Path(d["source_path"]).name
            items_data.append(d)

        if format.lower() == "csv":
            output = io.StringIO()
            # 写入 UTF-8 BOM 确保 Excel 直接双击打开中文零乱码
            output.write("\ufeff")
            writer = csv.writer(output)
            writer.writerow([
                "Item ID", "Status", "Action", "File Name", "File Size (Bytes)",
                "Shot Time", "Device", "Source Path", "Target Path",
                "Source Hash", "Target Hash / Fingerprint", "Verified", "Verify Level", "Error"
            ])
            for itm in items_data:
                st = itm.get("status") or ""
                is_verified = st in VERIFIED_STATUSES
                verify_level = (
                    "FULL_HASH" if st in ("VERIFIED", "VERIFIED_FULL_HASH")
                    else ("MULTIPOINT_SAMPLE" if st == "VERIFIED_SAMPLE" else ("SKIPPED_DUPLICATE" if st == "SKIPPED" else "NONE"))
                )
                writer.writerow([
                    itm["id"],
                    st,
                    itm["action"],
                    itm.get("file_name") or "",
                    itm["file_size"],
                    itm["shot_time"] or "",
                    itm["camera_model"] or "",
                    itm["source_path"],
                    itm["target_path"],
                    itm["source_hash"] or "",
                    itm["target_hash"] or "",
                    "YES" if is_verified else "NO",
                    verify_level,
                    itm["error_message"] or ""
                ])

            return Response(
                content=output.getvalue(),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f"attachment; filename=Cam2Nas_Report_{batch_id}.csv"}
            )
        else:
            export_payload = {
                "audit_title": "Cam2Nas Media Intake Integrity Certificate",
                "batch": batch_data,
                "items": items_data
            }
            return Response(
                content=json.dumps(export_payload, indent=2, ensure_ascii=False),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f"attachment; filename=Cam2Nas_Report_{batch_id}.json"}
            )


@router.get("/search")
def search_ledger(q: str, limit: int = 100):
    """跨批次全局搜索历史资产（支持根据文件名、Hash、设备、目标路径搜索）"""
    clean_q = (q or "").strip()
    if not clean_q:
        return {"query": q, "count": 0, "results": []}

    with get_readonly_db() as conn:
        cursor = conn.cursor()
        query = f"%{clean_q}%"
        rows = cursor.execute("""
            SELECT * FROM ledger
            WHERE file_hash LIKE ?
               OR original_name LIKE ?
               OR camera_model LIKE ?
               OR target_path LIKE ?
            ORDER BY imported_at DESC
            LIMIT ?
        """, (query, query, query, query, limit)).fetchall()

        return {
            "query": clean_q,
            "count": len(rows),
            "results": [dict(r) for r in rows]
        }


@router.delete("/batches/{batch_id}")
def delete_batch(batch_id: str):
    """删除指定批次记录及其关联记录（拦截正在运行的批次；绝不删除 NAS 物理素材）"""
    if batch_id in ACTIVE_PIPELINES:
        raise HTTPException(status_code=409, detail="该批次正在传输运行中，请先停止后再删除记录")

    with get_db() as conn:
        cursor = conn.cursor()
        batch = cursor.execute("SELECT id, status FROM batches WHERE id = ?", (batch_id,)).fetchone()
        if not batch:
            raise HTTPException(status_code=404, detail="批次不存在")
        cursor.execute("DELETE FROM ledger WHERE batch_id = ?", (batch_id,))
        cursor.execute("DELETE FROM batch_items WHERE batch_id = ?", (batch_id,))
        cursor.execute("DELETE FROM batches WHERE id = ?", (batch_id,))
    return {"status": "ok", "deleted_batch_id": batch_id}


@router.post("/clear-all")
def clear_all_batches():
    """清空所有历史总账与批次记录（保护物理素材安全，拦截运行中状态）"""
    if has_active_intake():
        raise HTTPException(status_code=409, detail="当前有入库任务正在运行，无法清空总账")

    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM ledger")
        cursor.execute("DELETE FROM batch_items")
        cursor.execute("DELETE FROM batches")
    return {"status": "ok", "message": "所有历史总账已重置为空白状态"}
