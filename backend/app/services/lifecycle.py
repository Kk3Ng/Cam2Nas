import os
import sys
import time
import logging
import threading
from typing import Callable, List, Optional
from ..database import get_readonly_db

logger = logging.getLogger("cam2nas.lifecycle")


class LifecycleManager:
    """
    智能进程生命周期守护器 (Watchdog):
    1. 支持注册多个活跃任务检测器（入库管线、通用直传、相册查重等，绝不相互覆盖）。
    2. 高频心跳检测可走纯内存零锁快速路径；关停裁决前走内存 + SQLite 双重校验。
    3. 默认常驻后台稳定运行，仅当用户显式点击退出或开启 CAM2NAS_AUTO_SHUTDOWN=true 且无任务运行时安全退出。
    """
    def __init__(self, grace_period: float = 60.0, startup_grace: float = 120.0):
        self.grace_period = grace_period
        self.startup_grace = startup_grace
        self.start_time = time.time()
        self.last_heartbeat = time.time()
        self.has_received_first_heartbeat = False
        self.auto_shutdown_enabled = os.environ.get("CAM2NAS_AUTO_SHUTDOWN", "false").lower() == "true"
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._active_checkers: List[Callable[[], bool]] = []
        self._shutdown_trigger: Optional[Callable[[], None]] = None

    def record_heartbeat(self):
        """记录来自前端的心跳"""
        self.last_heartbeat = time.time()
        self.has_received_first_heartbeat = True

    def register_active_checker(self, checker: Callable[[], bool]):
        """注册活跃任务检测函数（追加至检测列表，避免覆盖先前注册项）"""
        if checker not in self._active_checkers:
            self._active_checkers.append(checker)

    def is_busy(self, check_db: bool = True) -> bool:
        """判断系统当前是否有正在执行的入库/直传/哈希对账/查重任务"""
        # 1. 检查相册查重任务
        try:
            from .dedup_service import is_dedup_running
            if is_dedup_running():
                return True
        except Exception:
            pass

        # 2. 检查所有已注册的内存活跃管线 (Intake / DirectTransfer / AsyncScan 等)
        for checker in list(self._active_checkers):
            try:
                if checker():
                    return True
            except Exception:
                pass

        # 3. 检查 SQLite 数据库中是否有进行中的批次
        if check_db:
            try:
                with get_readonly_db() as conn:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM batches WHERE status IN ('IN_PROGRESS', 'VERIFYING')"
                    ).fetchone()
                    if row and row[0] > 0:
                        return True
            except Exception:
                pass

        return False

    def start(self, shutdown_trigger: Optional[Callable[[], None]] = None):
        if shutdown_trigger:
            self._shutdown_trigger = shutdown_trigger
        if not self.auto_shutdown_enabled:
            logger.info("CAM2NAS_AUTO_SHUTDOWN is disabled. Service will run persistently.")
            return

        self._running = True
        self._thread = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._thread.start()
        logger.info("Lifecycle watchdog started.")

    def stop(self):
        self._running = False

    def _watchdog_loop(self):
        while self._running:
            time.sleep(3.0)
            now = time.time()

            if not self.has_received_first_heartbeat:
                if now - self.start_time < self.startup_grace:
                    continue
                if not self.is_busy(check_db=True):
                    logger.info("[Lifecycle] 启动超时且未检测到前端接入，自动退出服务。")
                    self._do_shutdown()
                    break
                continue

            silence_duration = now - self.last_heartbeat
            if silence_duration > self.grace_period:
                if self.is_busy(check_db=True):
                    if int(silence_duration) % 15 < 3:
                        logger.info(f"[Lifecycle] 网页已断开 ({int(silence_duration)}s)，后台任务仍在运行，继续静默守护...")
                else:
                    logger.info("[Lifecycle] 网页已关闭且所有任务均已结束，自动安全退出。")
                    self._do_shutdown()
                    break

    def _do_shutdown(self):
        self._running = False
        if self._shutdown_trigger:
            try:
                self._shutdown_trigger()
            except Exception as e:
                logger.error(f"Error during shutdown trigger: {e}")

        # 清理运行时锁文件
        try:
            from ..config import RUNTIME_INFO_PATH
            if RUNTIME_INFO_PATH.exists():
                RUNTIME_INFO_PATH.unlink(missing_ok=True)
        except Exception:
            pass

        def exit_process():
            time.sleep(0.4)
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os._exit(0)

        threading.Thread(target=exit_process, daemon=True).start()


lifecycle_manager = LifecycleManager()
