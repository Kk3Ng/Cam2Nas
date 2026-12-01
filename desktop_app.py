import os
import sys
import json
import time
import socket
import threading
import subprocess
import webbrowser
from pathlib import Path

# 统一模块搜索路径：确保与 backend/main.py 内部一致采用 `app.*` 单例命名空间，杜绝双实例状态分裂
ROOT_DIR = Path(__file__).parent.resolve()
BACKEND_DIR = ROOT_DIR / "backend"
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    BUNDLE_DIR = Path(sys._MEIPASS)
    for p in (BUNDLE_DIR / "backend", BUNDLE_DIR):
        if p.exists() and str(p) not in sys.path:
            sys.path.insert(0, str(p))

for p in (BACKEND_DIR, ROOT_DIR):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import uvicorn
from main import app, find_available_port, write_runtime_info
from app.config import RUNTIME_INFO_PATH
from app.services.lifecycle import lifecycle_manager
from app.api.browse import register_native_dialog_handler
from app.api.intake import ACTIVE_PIPELINES, CANCELLATION_FLAGS as INTAKE_CANCEL
from app.api.transfer import ACTIVE_TRANSFERS, CANCELLATION_FLAGS as TRANSFER_CANCEL
from app.services.dedup_service import request_cancel_dedup

server_instance = None


def run_uvicorn_server(host: str, port: int):
    global server_instance
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        loop="asyncio"
    )
    server_instance = uvicorn.Server(config)
    server_instance.run()


def wait_for_server(host: str, port: int, timeout: float = 15.0) -> bool:
    """等待本地服务器端口成功就绪"""
    start = time.time()
    while time.time() - start < timeout:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex((host, port)) == 0:
                    return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def check_existing_instance() -> str:
    """检查是否已有正在运行的 Cam2Nas 实例，避免多开竞争同一数据库"""
    if not RUNTIME_INFO_PATH.exists():
        return ""
    try:
        info = json.loads(RUNTIME_INFO_PATH.read_text(encoding="utf-8"))
        host = info.get("host", "127.0.0.1")
        if host != "127.0.0.1":
            return ""
        port = int(info.get("port", 8000))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.4)
            if s.connect_ex((host, port)) == 0:
                return f"http://{host}:{port}"
    except Exception:
        pass
    return ""


def graceful_stop_all_tasks():
    """在退出前请求所有活跃传输/查重任务安全落盘停机"""
    try:
        request_cancel_dedup()
        for bid in list(ACTIVE_PIPELINES.keys()):
            INTAKE_CANCEL[bid] = True
            ACTIVE_PIPELINES[bid].is_cancelled = True
        for tid in list(ACTIVE_TRANSFERS.keys()):
            TRANSFER_CANCEL[tid] = True
            ACTIVE_TRANSFERS[tid].is_cancelled = True

        deadline = time.time() + 3.0
        while time.time() < deadline and (ACTIVE_PIPELINES or ACTIVE_TRANSFERS):
            time.sleep(0.1)
    except Exception:
        pass


def open_fallback_browser(url: str):
    """降级备用：以 Edge App 独立窗口模式打开或回退系统默认浏览器"""
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    ]
    for p in edge_paths:
        if os.path.exists(p):
            try:
                subprocess.Popen([p, f"--app={url}", "--window-size=1420,900"])
                return
            except Exception:
                pass
    webbrowser.open(url)


def main():
    existing_url = check_existing_instance()
    if existing_url:
        open_fallback_browser(existing_url)
        return

    host = "127.0.0.1"
    port = find_available_port(8000)
    write_runtime_info(host, port)

    t = threading.Thread(target=run_uvicorn_server, args=(host, port), daemon=True)
    t.start()

    url = f"http://{host}:{port}"
    wait_for_server(host, port)

    used_pywebview = False
    try:
        import webview

        window = webview.create_window(
            title="Cam2Nas · 影像资产入库与 NAS 审计工作站",
            url=url,
            width=1560,
            height=960,
            min_size=(1100, 720),
            background_color="#09090b",
            confirm_close=False
        )

        # 注册 pywebview 原生文件/目录选择对话框供后端 API 直接调用（线程安全且体验原生）
        def _webview_dialog(mode: str, title: str, initial_dir: str = None):
            dlg_type = webview.FOLDER_DIALOG if mode == "folder" else webview.OPEN_DIALOG
            allow_multi = (mode == "files")
            kwargs = {"allow_multiple": allow_multi}
            if initial_dir and os.path.exists(initial_dir):
                kwargs["directory"] = initial_dir
            res = window.create_file_dialog(dlg_type, **kwargs)
            if not res:
                return []
            if isinstance(res, str):
                return [os.path.abspath(res)]
            return [os.path.abspath(str(p)) for p in res]

        register_native_dialog_handler(_webview_dialog)

        def on_closing():
            if lifecycle_manager.is_busy(check_db=True):
                try:
                    import ctypes
                    # MB_OKCANCEL | MB_ICONWARNING | MB_DEFBUTTON2
                    ans = ctypes.windll.user32.MessageBoxW(
                        0,
                        "当前仍有正在执行的传输或查重任务！\n\n点击【确定】将安全中止当前操作（保留已完成记录与大文件断点）并退出；\n点击【取消】可继续留在后台执行。",
                        "Cam2Nas 任务运行保护",
                        0x00000001 | 0x00000030 | 0x00000100
                    )
                    if ans != 1:  # IDOK == 1
                        return False
                except Exception:
                    pass
                graceful_stop_all_tasks()
            return True

        def on_closed():
            try:
                if RUNTIME_INFO_PATH.exists():
                    RUNTIME_INFO_PATH.unlink(missing_ok=True)
            except Exception:
                pass
            if server_instance:
                server_instance.should_exit = True

        window.events.closing += on_closing
        window.events.closed += on_closed

        icon_path = ROOT_DIR / "app_icon.ico"
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            icon_path = Path(sys._MEIPASS) / "app_icon.ico"

        start_kwargs = {"gui": "edgechromium", "debug": False}
        if icon_path.exists():
            start_kwargs["icon"] = str(icon_path)

        webview.start(**start_kwargs)
        used_pywebview = True
    except Exception as e:
        print(f"[*] pywebview 原生窗口未启用 ({e})，自动切换至独立客户端窗口模式...")

    if not used_pywebview:
        open_fallback_browser(url)
        try:
            while t.is_alive():
                time.sleep(1.0)
        except KeyboardInterrupt:
            graceful_stop_all_tasks()
            if server_instance:
                server_instance.should_exit = True


if __name__ == "__main__":
    main()
