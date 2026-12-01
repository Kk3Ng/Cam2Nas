import time
import pytest
from fastapi.testclient import TestClient
from main import app
from app.services.lifecycle import LifecycleManager
from app.database import init_db, get_db

client = TestClient(app, base_url="http://127.0.0.1")

def test_system_ping_and_heartbeat():
    res = client.get("/api/system/ping")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["app"] == "Cam2Nas"

    h_res = client.post("/api/system/heartbeat")
    assert h_res.status_code == 200
    h_data = h_res.json()
    assert h_data["status"] == "alive"

def test_lifecycle_manager_busy_detection():
    init_db()
    mgr = LifecycleManager(grace_period=1.0, startup_grace=1.0)

    # 初始状态无任务
    assert mgr.is_busy() is False

    # 注册内存任务检测器
    is_active = True
    mgr.register_active_checker(lambda: is_active)
    assert mgr.is_busy() is True

    is_active = False
    assert mgr.is_busy() is False

    # 数据库写入 IN_PROGRESS 任务
    with get_db() as conn:
        conn.execute("""
            INSERT INTO batches (id, source_dir, target_dir, rule_template, status, total_files, created_at)
            VALUES ('test_busy_batch', 'C:/src', 'C:/tgt', '{OriginalName}', 'IN_PROGRESS', 10, '2026-09-10T12:00:00')
        """)

    assert mgr.is_busy() is True

    # 清除测试任务
    with get_db() as conn:
        conn.execute("DELETE FROM batches WHERE id = 'test_busy_batch'")

    assert mgr.is_busy() is False

def test_lifecycle_heartbeat_silence():
    mgr = LifecycleManager(grace_period=0.2, startup_grace=0.2)
    assert mgr.has_received_first_heartbeat is False

    mgr.record_heartbeat()
    assert mgr.has_received_first_heartbeat is True
    t1 = mgr.last_heartbeat

    time.sleep(0.05)
    mgr.record_heartbeat()
    assert mgr.last_heartbeat > t1
