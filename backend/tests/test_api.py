import os
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from main import app
from app.services.hasher import compute_file_hash

client = TestClient(app, base_url="http://127.0.0.1")

def test_api_drives_list():
    res = client.get("/api/drives")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)
    assert len(data) > 0
    assert "mountpoint" in data[0]

def test_api_check_writable(tmp_path):
    res = client.post("/api/drives/check-writable", json={"path": str(tmp_path)})
    assert res.status_code == 200
    data = res.json()
    assert data["writable"] is True
    assert data["free_bytes"] > 0

def test_api_full_scan_and_export_flow(tmp_path):
    src = tmp_path / "sdcard"
    src.mkdir()
    tgt = tmp_path / "nas"
    tgt.mkdir()

    # 创建测试文件
    f1 = src / "DSC_20260910_0001.JPG"
    f1.write_bytes(b"api_test_image_1")
    f2 = src / "DSC_20260910_0001.ARW"
    f2.write_bytes(b"api_test_raw_1")

    # 1. 调用扫描 API
    scan_res = client.post("/api/scan", json={
        "source_dir": str(src),
        "target_dir": str(tgt),
        "template": "{YYYY}/{YYYY-MM-DD}/{Event}/{Device}",
        "event_name": "TibetRoadtrip",
        "device_override": "Sony A7M4"
    })
    assert scan_res.status_code == 200
    scan_data = scan_res.json()
    batch_id = scan_data["batch_id"]
    assert scan_data["stats"]["total_files"] == 2
    assert scan_data["stats"]["paired_groups_count"] == 1

    # 2. 检查批次已在数据库生成
    batches_res = client.get("/api/ledger/batches")
    assert batches_res.status_code == 200
    b_list = batches_res.json()["batches"]
    assert any(b["id"] == batch_id for b in b_list)

    # 3. 导出报告 (JSON)
    export_json = client.get(f"/api/ledger/batches/{batch_id}/export?format=json")
    assert export_json.status_code == 200
    assert export_json.json()["audit_title"] == "Cam2Nas Media Intake Integrity Certificate"

    # 4. 导出报告 (CSV)
    export_csv = client.get(f"/api/ledger/batches/{batch_id}/export?format=csv")
    assert export_csv.status_code == 200
    assert "Item ID,Status,Action" in export_csv.text

    # 5. 删除单个批次
    del_res = client.delete(f"/api/ledger/batches/{batch_id}")
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "ok"

    # 再次查询应无此批次
    batches_res2 = client.get("/api/ledger/batches")
    assert not any(b["id"] == batch_id for b in batches_res2.json()["batches"])

def test_api_browse_and_mkdir(tmp_path):
    # 1. 浏览空路径 -> 返回驱动器
    root_res = client.get("/api/browse")
    assert root_res.status_code == 200
    assert len(root_res.json()["items"]) > 0

    # 2. 浏览指定临时目录
    sub_dir = tmp_path / "level1"
    sub_dir.mkdir()
    (sub_dir / "child_a").mkdir()
    (sub_dir / "child_b").mkdir()

    browse_res = client.get(f"/api/browse?path={str(sub_dir)}")
    assert browse_res.status_code == 200
    data = browse_res.json()
    folder_names = [it["name"] for it in data["items"]]
    assert "child_a" in folder_names
    assert "child_b" in folder_names

    # 3. 创建新子目录
    mkdir_res = client.post("/api/browse/mkdir", json={
        "parent_path": str(sub_dir),
        "folder_name": "child_c_new"
    })
    assert mkdir_res.status_code == 200
    assert (sub_dir / "child_c_new").exists()
