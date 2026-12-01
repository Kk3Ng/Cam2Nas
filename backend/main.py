import os
import sys
import json
import socket
import webbrowser
import threading
import re
import uvicorn
from pathlib import Path
from contextlib import asynccontextmanager

# 确保 backend 根目录始终在 Python 模块搜索路径最前方（统一使用 app.* 导入前缀，杜绝双实例分裂）
BACKEND_ROOT = Path(__file__).parent.resolve()
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import LOGS_DIR, RUNTIME_INFO_PATH, setup_logging

setup_logging()

# 确保在 pythonw / PyInstaller 无控制台窗口模式下运行不会因 stdout/stderr 为 None 抛异常
_fallback_log_handle = None
if sys.stdout is None or sys.stderr is None:
    _fallback_log_handle = open(LOGS_DIR / "console_fallback.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _fallback_log_handle
    if sys.stderr is None:
        sys.stderr = _fallback_log_handle

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from app.database import init_db, recover_interrupted_tasks
from app.api import drives, scan, intake, ledger, settings, browse, system, dedup, transfer
from app.api.intake import has_active_intake
from app.api.transfer import has_active_transfer
from app.api.scan import is_scan_active
from app.services.lifecycle import lifecycle_manager

# 确保数据库表已初始化
init_db()

# 绑定所有活跃任务检测器（列表追加，互不覆盖）
lifecycle_manager.register_active_checker(has_active_intake)
lifecycle_manager.register_active_checker(has_active_transfer)
lifecycle_manager.register_active_checker(is_scan_active)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    recover_interrupted_tasks()
    lifecycle_manager.start()
    yield
    lifecycle_manager.stop()
    try:
        if RUNTIME_INFO_PATH.exists():
            RUNTIME_INFO_PATH.unlink(missing_ok=True)
    except Exception:
        pass


app = FastAPI(
    title="Cam2Nas - 相机与影像资产入库工作站",
    description="面向摄影师与个人 NAS 打造的高可靠影像入库、直传与查重审计系统。",
    version="2.0.0",
    lifespan=lifespan
)

# 安全收敛本地 CORS（仅允许本机 localhost / 127.0.0.1 任意端口访问，阻断公网恶意网页跨域越权）
LOCAL_ORIGIN = r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$"

@app.middleware("http")
async def require_local_origin(request, call_next):
    origin = request.headers.get("origin")
    if origin is not None and not re.fullmatch(LOCAL_ORIGIN, origin):
        return PlainTextResponse("A local origin is required.", status_code=403)
    return await call_next(request)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=LOCAL_ORIGIN,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册 API 路由
app.include_router(system.router)
app.include_router(drives.router)
app.include_router(scan.router)
app.include_router(intake.router)
app.include_router(ledger.router)
app.include_router(settings.router)
app.include_router(browse.router)
app.include_router(dedup.router)
app.include_router(transfer.router)


def _find_static_dir() -> Path:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS)
        candidates.extend([base / "static", base / "backend" / "static"])
    base_file = Path(__file__).parent
    candidates.extend([base_file / "static", base_file.parent / "frontend" / "dist"])
    for c in candidates:
        if c.exists() and (c / "index.html").exists():
            return c.resolve()
    return candidates[0].resolve()


static_dir = _find_static_dir()
if static_dir.exists() and (static_dir / "index.html").exists():
    assets_dir = static_dir / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        # 严格拦截 API 404 与任何路径穿越 / 盘符覆盖 / UNC 注入企图 (C-04 安全修复)
        if full_path.startswith("api/") or full_path == "api":
            raise HTTPException(status_code=404, detail="API endpoint not found")

        cleaned = full_path.lstrip("/\\")
        if cleaned and ":" not in cleaned and ".." not in cleaned:
            try:
                candidate = (static_dir / cleaned).resolve()
                if candidate.is_relative_to(static_dir) and candidate.is_file():
                    return FileResponse(str(candidate))
            except Exception:
                pass

        return FileResponse(str(static_dir / "index.html"))
else:
    @app.get("/")
    def index_placeholder():
        return {
            "message": "Cam2Nas 后端 API 服务已就绪！",
            "api_docs": "/docs",
            "status": "Ready"
        }


def write_runtime_info(host: str, port: int) -> None:
    """记录当前运行实例的 PID 与动态端口，供启动脚本唤醒与停止脚本精准关停"""
    try:
        RUNTIME_INFO_PATH.parent.mkdir(parents=True, exist_ok=True)
        RUNTIME_INFO_PATH.write_text(
            json.dumps({"host": host, "port": port, "pid": os.getpid()}, indent=2),
            encoding="utf-8"
        )
    except Exception:
        pass


def find_available_port(start_port: int = 8000, max_attempts: int = 30) -> int:
    """寻找可用本地端口；若范围全被占用则向操作系统申请随机空闲端口"""
    for port in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def open_browser_later(port: int):
    import time
    time.sleep(1.0)
    webbrowser.open(f"http://127.0.0.1:{port}")


if __name__ == "__main__":
    configured_port = int(os.environ.get("CAM2NAS_PORT", 8000))
    host = "127.0.0.1"

    port = find_available_port(configured_port)
    write_runtime_info(host, port)

    if port != configured_port:
        print(f"[*] 提示: 端口 {configured_port} 已被占用，自动切换至可用端口 {port}")

    if os.environ.get("AUTO_OPEN_BROWSER", "true").lower() == "true":
        threading.Thread(target=open_browser_later, args=(port,), daemon=True).start()

    print("=" * 60)
    print("  Cam2Nas 相机与影像资产入库工作站 正在启动...")
    print(f"  本地访问地址: http://{host}:{port}")
    print(f"  API 文档地址: http://{host}:{port}/docs")
    print("=" * 60)

    uvicorn.run(app, host=host, port=port, log_level="info")
