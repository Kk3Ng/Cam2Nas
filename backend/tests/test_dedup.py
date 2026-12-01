import os
import shutil
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from main import app
from app.services.dedup_service import (
    scan_exact_duplicates,
    quarantine_duplicates,
    restore_quarantined,
    get_dedup_progress,
    QUARANTINE_DIR_NAME
)

import pytest
import app.services.dedup_service as dedup_mod

client = TestClient(app, base_url="http://127.0.0.1")

@pytest.fixture(autouse=True)
def isolate_dedup_cache(tmp_path, monkeypatch):
    test_cache_file = tmp_path / "dedup_cache" / "latest_dedup_result.json"
    monkeypatch.setattr(dedup_mod, "DEDUP_CACHE_FILE", test_cache_file)

def test_dedup_progress_endpoint():
    response = client.get("/api/dedup/progress")
    assert response.status_code == 200
    data = response.json()
    assert "is_running" in data
    assert "phase" in data
    assert "message" in data

def test_exact_dedup_cross_folders_and_quarantine_flow():
    with tempfile.TemporaryDirectory() as base_temp:
        base_path = Path(base_temp)
        folder_a = base_path / "Album_A"
        folder_b = base_path / "Album_B"
        folder_a.mkdir()
        folder_b.mkdir()

        content_dup = b"IDENTICAL_PHOTO_DATA_CONTENT_1234567890" * 100
        content_diff = b"DIFFERENT_UNIQUE_PHOTO_DATA_0987654321" * 100

        file_a1 = folder_a / "IMG_001.jpg"
        file_a1.write_bytes(content_dup)

        file_b1 = folder_b / "IMG_001_copy.jpg"
        file_b1.write_bytes(content_dup)

        file_a2 = folder_a / "IMG_002_unique.jpg"
        file_a2.write_bytes(content_diff)

        result = scan_exact_duplicates([str(folder_a), str(folder_b)], scan_all_files=True)
        assert result["total_scanned_files"] == 3
        assert result["duplicate_groups_count"] == 1
        assert result["total_redundant_files"] == 1

        group = result["groups"][0]
        assert len(group["items"]) == 2

        items = group["items"]
        keep_items = [it for it in items if it["recommendation"] == "KEEP"]
        quarantine_items = [it for it in items if it["recommendation"] == "QUARANTINE"]
        assert len(keep_items) == 1
        assert len(quarantine_items) == 1

        item_to_quarantine = quarantine_items[0]

        q_result = quarantine_duplicates([str(folder_a), str(folder_b)], [item_to_quarantine])
        assert q_result["quarantined_count"] == 1
        assert not Path(item_to_quarantine["path"]).exists()

        manifest_path = q_result["manifest_path"]
        assert Path(manifest_path).exists()

        r_result = restore_quarantined(manifest_path)
        assert r_result["restored_count"] == 1
        assert Path(item_to_quarantine["path"]).exists()
        assert Path(item_to_quarantine["path"]).read_bytes() == content_dup

def test_dedup_cache_endpoints():
    """测试排查结果自动持久化存档、摘要查询、完整载入与清除"""
    # 1. 触发一次扫描
    with tempfile.TemporaryDirectory() as temp_dir:
        p1 = Path(temp_dir) / "test1.jpg"
        p2 = Path(temp_dir) / "test2.jpg"
        p1.write_bytes(b"SAME_CONTENT_FOR_CACHE")
        p2.write_bytes(b"SAME_CONTENT_FOR_CACHE")

        res_scan = client.post("/api/dedup/scan", json={
            "target_dirs": [temp_dir],
            "mode": "EXACT",
            "scan_all_files": True
        })
        assert res_scan.status_code == 200

        # 2. 验证摘要接口返回 has_cache == True
        res_cache = client.get("/api/dedup/cache")
        assert res_cache.status_code == 200
        summary = res_cache.json()
        assert summary["has_cache"] is True
        assert summary["duplicate_groups_count"] == 1

        # 3. 验证完整载入接口
        res_load = client.get("/api/dedup/cache/load")
        assert res_load.status_code == 200
        full_data = res_load.json()
        assert len(full_data["groups"]) == 1

        # 4. 验证清理缓存接口
        res_del = client.delete("/api/dedup/cache")
        assert res_del.status_code == 200
        assert client.get("/api/dedup/cache").json()["has_cache"] is False
