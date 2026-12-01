import os
import tempfile
import logging
import pytest
from pathlib import Path

# Route module-level initialization during test discovery into a private workspace.
_session_dir = tempfile.TemporaryDirectory(prefix="cam2nas-tests-")
os.environ["CAM2NAS_DATA_DIR"] = _session_dir.name

def pytest_sessionfinish(session, exitstatus):
    logger = logging.getLogger("cam2nas")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    _session_dir.cleanup()

@pytest.fixture(autouse=True)
def synthetic_drive_list(monkeypatch, tmp_path):
    from app.api import browse, drives
    def list_drives():
        return [{"mountpoint": str(tmp_path), "device": str(tmp_path), "fstype": "test",
                 "total_bytes": 1024**3, "free_bytes": 1024**3, "used_bytes": 0,
                 "is_removable": True, "is_remote": False}]
    monkeypatch.setattr(browse, "get_available_drives", list_drives)
    monkeypatch.setattr(drives, "get_available_drives", list_drives)

@pytest.fixture(autouse=True)
def isolate_test_database(monkeypatch, tmp_path):
    """为每个测试隔离独立的数据库目录，防止测试数据相互污染"""
    test_data_dir = tmp_path / "cam2nas_test_data"
    test_data_dir.mkdir(parents=True, exist_ok=True)

    # 动态修改 config 中的路径
    import app.config as config
    monkeypatch.setattr(config, "APP_DIR", test_data_dir)
    monkeypatch.setattr(config, "DB_PATH", test_data_dir / "cam2nas.db")

    import app.database as database
    monkeypatch.setattr(database, "DB_PATH", test_data_dir / "cam2nas.db")

    # 重新初始化数据库
    database.init_db()

    yield
