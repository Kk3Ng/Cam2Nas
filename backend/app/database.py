import sqlite3
from datetime import datetime
from contextlib import contextmanager
from .config import DB_PATH

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn

@contextmanager
def get_db():
    """读写事务上下文（自动提交或回滚）"""
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

@contextmanager
def get_readonly_db():
    """轻量只读查询上下文（免除无谓的 commit 写同步开销）"""
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()

def init_db():
    """初始化数据库表结构与 WAL 高并发模式（支持旧库平滑迁移）"""
    with get_db() as conn:
        cursor = conn.cursor()
        # 数据库级持久化开启 WAL 模式与合理缓存页
        cursor.execute("PRAGMA journal_mode = WAL;")
        cursor.execute("PRAGMA synchronous = NORMAL;")
        cursor.execute("PRAGMA cache_size = -16000;")  # 16MB 页缓存

        # 1. 历史入库总账本 (Ledger)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS ledger (
            file_hash TEXT PRIMARY KEY,
            file_size INTEGER NOT NULL,
            original_name TEXT NOT NULL,
            file_ext TEXT NOT NULL,
            camera_make TEXT,
            camera_model TEXT,
            shot_time TEXT,
            source_path TEXT,
            target_path TEXT NOT NULL,
            imported_at TEXT NOT NULL,
            batch_id TEXT NOT NULL,
            verify_status TEXT NOT NULL,
            verify_time TEXT NOT NULL
        );
        """)

        # 2. 批次记录 (Batches)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS batches (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            source_dir TEXT NOT NULL,
            target_dir TEXT NOT NULL,
            rule_template TEXT NOT NULL,
            event_name TEXT,
            device_override TEXT,
            status TEXT NOT NULL, -- PLANNING, IN_PROGRESS, VERIFYING, COMPLETED, PARTIAL_FAILURE, FAILED, INTERRUPTED
            safe_to_format INTEGER DEFAULT 0, -- 1: 本次扫描范围内全部验证通过且无遗漏, 0: 不可清卡
            total_files INTEGER DEFAULT 0,
            success_count INTEGER DEFAULT 0,
            fail_count INTEGER DEFAULT 0,
            skip_count INTEGER DEFAULT 0,
            excluded_count INTEGER DEFAULT 0,
            unrecognized_count INTEGER DEFAULT 0,
            total_bytes INTEGER DEFAULT 0,
            copied_bytes INTEGER DEFAULT 0,
            error_summary TEXT,
            completed_at TEXT
        );
        """)

        # 3. 批次明细项 (Batch Items)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS batch_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            file_name TEXT,
            source_path TEXT NOT NULL,
            target_path TEXT NOT NULL,
            relative_target_path TEXT NOT NULL,
            file_hash TEXT,
            file_size INTEGER NOT NULL,
            shot_time TEXT,
            camera_make TEXT,
            camera_model TEXT,
            file_type TEXT,
            action TEXT NOT NULL, -- COPY, SKIP_DUPLICATE, RESOLVE_CONFLICT, EXCLUDED, ERROR
            pair_group_id TEXT,
            pair_role TEXT,
            status TEXT NOT NULL, -- PENDING, COPYING, VERIFYING, VERIFIED_FULL_HASH, VERIFIED_SAMPLE, FAILED, SKIPPED
            source_hash TEXT,
            target_hash TEXT,
            error_message TEXT,
            updated_at TEXT,
            FOREIGN KEY (batch_id) REFERENCES batches (id) ON DELETE CASCADE
        );
        """)

        # 4. 通用文件直传任务持久化表 (Transfer Tasks) —— 支持断网/重启后查看与恢复续传
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS transfer_tasks (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            target_dir TEXT NOT NULL,
            conflict_mode TEXT NOT NULL,
            preserve_structure INTEGER DEFAULT 1,
            status TEXT NOT NULL, -- PLANNED, IN_PROGRESS, COMPLETED, PARTIAL_FAILURE, FAILED, INTERRUPTED
            total_files INTEGER DEFAULT 0,
            success_count INTEGER DEFAULT 0,
            skip_count INTEGER DEFAULT 0,
            conflict_count INTEGER DEFAULT 0,
            fail_count INTEGER DEFAULT 0,
            total_bytes INTEGER DEFAULT 0,
            copied_bytes INTEGER DEFAULT 0,
            summary_verdict TEXT,
            items_json TEXT,
            errors_json TEXT,
            completed_at TEXT
        );
        """)

        # 5. 系统设置表 (Settings)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """)

        # 旧版数据库列平滑迁移（幂等检测）
        batch_cols = {row["name"] for row in cursor.execute("PRAGMA table_info(batches)").fetchall()}
        if "excluded_count" not in batch_cols:
            cursor.execute("ALTER TABLE batches ADD COLUMN excluded_count INTEGER DEFAULT 0;")
        if "unrecognized_count" not in batch_cols:
            cursor.execute("ALTER TABLE batches ADD COLUMN unrecognized_count INTEGER DEFAULT 0;")

        item_cols = {row["name"] for row in cursor.execute("PRAGMA table_info(batch_items)").fetchall()}
        if "file_name" not in item_cols:
            cursor.execute("ALTER TABLE batch_items ADD COLUMN file_name TEXT;")

        # 清理早期重复主键索引，建立精准高频索引
        cursor.execute("DROP INDEX IF EXISTS idx_ledger_hash;")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ledger_shot_time ON ledger(shot_time);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_ledger_batch_id ON ledger(batch_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batches_status ON batches(status);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batch_items_batch ON batch_items(batch_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_batch_items_status ON batch_items(status);")

def recover_interrupted_tasks() -> int:
    """
    进程启动自愈巡检：
    将上次进程异常退出/断电遗留的 IN_PROGRESS / VERIFYING 任务自动修正为 INTERRUPTED，
    防止僵尸状态永久锁死 lifecycle_manager.is_busy()，并允许用户在界面一键断点续跑。
    """
    now_str = datetime.now().isoformat()
    recovered = 0
    with get_db() as conn:
        cur = conn.cursor()
        res1 = cur.execute("""
            UPDATE batches
            SET status = 'INTERRUPTED',
                safe_to_format = 0,
                error_summary = COALESCE(error_summary || char(10), '') || '[系统自愈] 上次运行异常中断，已保留已完成记录与临时断点，可安全继续执行。',
                completed_at = ?
            WHERE status IN ('IN_PROGRESS', 'VERIFYING')
        """, (now_str,))
        recovered += res1.rowcount

        cur.execute("""
            UPDATE batch_items
            SET status = 'PENDING',
                updated_at = ?
            WHERE status IN ('COPYING', 'VERIFYING')
        """, (now_str,))

        res2 = cur.execute("""
            UPDATE transfer_tasks
            SET status = 'INTERRUPTED',
                summary_verdict = '上次进程异常中断，已保留断点临时文件，可随时继续传输。',
                completed_at = ?
            WHERE status = 'IN_PROGRESS'
        """, (now_str,))
        recovered += res2.rowcount

    return recovered
