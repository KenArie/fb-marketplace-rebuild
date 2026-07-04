import sqlite3
import os
from pathlib import Path
from contextlib import contextmanager
from typing import Generator

DB_DIR = Path(__file__).parent.parent / "db"
DB_DIR.mkdir(exist_ok=True)
DB_PATH = DB_DIR / "fb_marketplace.db"


def get_db_path() -> str:
    return str(DB_PATH)


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Optimasi performa dan kecepatan baca/tulis
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA cache_size=-64000;") # 64MB cache
    conn.execute("PRAGMA temp_store=MEMORY;")
    try:
        yield conn
    finally:
        # Checkpoint WAL on close to prevent unbounded WAL growth
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        conn.close()


def init_db() -> None:
    """Initialize database with all tables from architecture blueprint."""
    with get_connection() as conn:
        cursor = conn.cursor()

        # accounts table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                cloak_profile_path TEXT NOT NULL,
                cdp_port INTEGER UNIQUE NOT NULL,
                proxy_type TEXT DEFAULT 'none',
                proxy_host TEXT,
                proxy_port INTEGER,
                proxy_username TEXT,
                proxy_password TEXT,
                status TEXT DEFAULT 'stopped',
                health_score INTEGER DEFAULT 100,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # action_mode: per-account executor mode (mirror | fallback | auto)
        try:
            cursor.execute("ALTER TABLE accounts ADD COLUMN action_mode TEXT DEFAULT 'auto'")
        except Exception:
            pass

        # listings table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS listings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                fb_listing_id TEXT UNIQUE,
                title TEXT NOT NULL,
                price INTEGER NOT NULL,
                category TEXT,
                status TEXT DEFAULT 'active',
                date_posted TEXT,
                location TEXT,
                insights_clicks INTEGER DEFAULT 0,
                insights_saves INTEGER DEFAULT 0,
                insights_shares INTEGER DEFAULT 0,
                groups_count INTEGER DEFAULT 0,
                views INTEGER DEFAULT 0,
                messages_count INTEGER DEFAULT 0,
                leads_count INTEGER DEFAULT 0,
                clicks_7d INTEGER DEFAULT 0,
                clicks_14d INTEGER DEFAULT 0,
                clicks_30d INTEGER DEFAULT 0,
                trend_7d REAL DEFAULT 0.0,
                trend_14d REAL DEFAULT 0.0,
                trend_30d REAL DEFAULT 0.0,
                custom_id TEXT,
                fb_tip TEXT,
                thumbnail_path TEXT,
                scraped_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                published_at TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
            )
        """)

        # messages table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                thread_id TEXT NOT NULL,
                buyer_name TEXT,
                content TEXT,
                direction TEXT CHECK(direction IN ('incoming', 'outgoing')),
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                is_read BOOLEAN DEFAULT FALSE,
                listing_title TEXT,
                fb_listing_id TEXT,
                FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
            )
        """)

        # tasks table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                type TEXT NOT NULL,
                account_id INTEGER,
                status TEXT DEFAULT 'pending',
                scheduled_time TIMESTAMP,
                completed_time TIMESTAMP,
                result TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE SET NULL
            )
        """)

        # cron_jobs table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cron_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                account_ids TEXT,
                schedule TEXT NOT NULL,
                schedule_type TEXT DEFAULT 'cron',  -- 'cron' or 'interval'
                interval_minutes INTEGER,  -- for interval type
                cron_expression TEXT,      -- for cron type (e.g., '0 0 * * *' for daily 00:00)
                timezone TEXT DEFAULT 'Asia/Jakarta',
                enabled BOOLEAN DEFAULT TRUE,
                last_run TIMESTAMP,
                next_run TIMESTAMP,
                config_json TEXT,          -- JSON config for job-specific settings
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # telegram_settings table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS telegram_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_token TEXT,
                webhook_url TEXT,
                webhook_secret TEXT,
                chat_id INTEGER DEFAULT 0,
                enabled BOOLEAN DEFAULT 0,
                notifications TEXT DEFAULT '{}',
                per_account_notifications TEXT DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # generic settings table for AI, cookies, etc.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # micro_skills table for custom LLM prompts
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS micro_skills (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                system_prompt TEXT NOT NULL,
                max_tokens INTEGER DEFAULT 150,
                temperature REAL DEFAULT 0.7,
                params TEXT DEFAULT '[]',
                is_custom BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # action_logs table for observer/event-driven actions
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS action_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                listing_id INTEGER,
                action TEXT,
                event_type TEXT,
                data TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
            )
        """)

        # Run migrations for existing databases
        _run_migrations(cursor)

        # Create indexes for common queries
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_listings_account ON listings(account_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_messages_account ON messages(account_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_tasks_account ON tasks(account_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_listings_status ON listings(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_listings_fb_id ON listings(fb_listing_id)")

        conn.commit()


def _run_migrations(cursor) -> None:
    """Run migrations for existing databases to add new columns."""
    # Check existing columns in listings table
    cursor.execute("PRAGMA table_info(listings)")
    columns = {row[1] for row in cursor.fetchall()}
    
    migrations = [
        ("date_posted", "ALTER TABLE listings ADD COLUMN date_posted TEXT"),
        ("location", "ALTER TABLE listings ADD COLUMN location TEXT"),
        ("insights_clicks", "ALTER TABLE listings ADD COLUMN insights_clicks INTEGER DEFAULT 0"),
        ("insights_saves", "ALTER TABLE listings ADD COLUMN insights_saves INTEGER DEFAULT 0"),
        ("insights_shares", "ALTER TABLE listings ADD COLUMN insights_shares INTEGER DEFAULT 0"),
        ("groups_count", "ALTER TABLE listings ADD COLUMN groups_count INTEGER DEFAULT 0"),
        ("scraped_at", "ALTER TABLE listings ADD COLUMN scraped_at TIMESTAMP"),
        ("leads_count", "ALTER TABLE listings ADD COLUMN leads_count INTEGER DEFAULT 0"),
        ("clicks_7d", "ALTER TABLE listings ADD COLUMN clicks_7d INTEGER DEFAULT 0"),
        ("clicks_14d", "ALTER TABLE listings ADD COLUMN clicks_14d INTEGER DEFAULT 0"),
        ("clicks_30d", "ALTER TABLE listings ADD COLUMN clicks_30d INTEGER DEFAULT 0"),
        ("trend_7d", "ALTER TABLE listings ADD COLUMN trend_7d REAL DEFAULT 0.0"),
        ("trend_14d", "ALTER TABLE listings ADD COLUMN trend_14d REAL DEFAULT 0.0"),
        ("trend_30d", "ALTER TABLE listings ADD COLUMN trend_30d REAL DEFAULT 0.0"),
        ("thumbnail_path", "ALTER TABLE listings ADD COLUMN thumbnail_path TEXT"),
        ("fb_tip", "ALTER TABLE listings ADD COLUMN fb_tip TEXT"),
        ("customId", "ALTER TABLE listings ADD COLUMN customId TEXT"),
        ("fb_listing_id_unique", "CREATE UNIQUE INDEX IF NOT EXISTS idx_listings_account_fb_id ON listings(account_id, fb_listing_id) WHERE fb_listing_id IS NOT NULL"),
    ]
    
    for col_name, sql in migrations:
        if col_name not in columns and not col_name.endswith("_unique"):
            try:
                cursor.execute(sql)
            except sqlite3.OperationalError:
                pass  # Column might already exist
        elif col_name.endswith("_unique"):
            try:
                cursor.execute(sql)
            except sqlite3.OperationalError:
                pass

    # Migrations for cron_jobs table
    cursor.execute("PRAGMA table_info(cron_jobs)")
    cron_columns = {row[1] for row in cursor.fetchall()}
    
    cron_migrations = [
        ("schedule_type", "ALTER TABLE cron_jobs ADD COLUMN schedule_type TEXT DEFAULT 'cron'"),
        ("interval_minutes", "ALTER TABLE cron_jobs ADD COLUMN interval_minutes INTEGER"),
        ("cron_expression", "ALTER TABLE cron_jobs ADD COLUMN cron_expression TEXT"),
        ("timezone", "ALTER TABLE cron_jobs ADD COLUMN timezone TEXT DEFAULT 'Asia/Jakarta'"),
        ("next_run", "ALTER TABLE cron_jobs ADD COLUMN next_run TIMESTAMP"),
        ("config_json", "ALTER TABLE cron_jobs ADD COLUMN config_json TEXT"),
        ("updated_at", "ALTER TABLE cron_jobs ADD COLUMN updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"),
    ]
    
    for col_name, sql in cron_migrations:
        if col_name not in cron_columns:
            try:
                cursor.execute(sql)
            except sqlite3.OperationalError:
                pass
    
    # Migrations for messages table
    cursor.execute("PRAGMA table_info(messages)")
    messages_columns = {row[1] for row in cursor.fetchall()}
    
    messages_migrations = [
        ("listing_title", "ALTER TABLE messages ADD COLUMN listing_title TEXT"),
        ("fb_listing_id", "ALTER TABLE messages ADD COLUMN fb_listing_id TEXT"),
        ("buyer_avatar", "ALTER TABLE messages ADD COLUMN buyer_avatar TEXT"),
        ("listing_price", "ALTER TABLE messages ADD COLUMN listing_price TEXT"),
        ("listing_photo", "ALTER TABLE messages ADD COLUMN listing_photo TEXT"),
    ]
    
    for col_name, sql in messages_migrations:
        if col_name not in messages_columns:
            try:
                cursor.execute(sql)
            except sqlite3.OperationalError:
                pass

    # Checkpoints table for self-healing
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS checkpoints (
            task_id TEXT PRIMARY KEY,
            task_type TEXT NOT NULL,
            account_id INTEGER NOT NULL,
            step INTEGER DEFAULT 0,
            total_steps INTEGER DEFAULT 1,
            data TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # Migrations for telegram settings table
    cursor.execute("PRAGMA table_info(telegram_settings)")
    telegram_columns = {row[1] for row in cursor.fetchall()}
    
    if not telegram_columns:
        # Create table if it doesn't exist
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS telegram_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot_token TEXT,
                webhook_url TEXT,
                webhook_secret TEXT,
                chat_id INTEGER DEFAULT 0,
                enabled BOOLEAN DEFAULT 0,
                notifications TEXT DEFAULT '{}',
                per_account_notifications TEXT DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

    # Migrations for micro_skills table
    cursor.execute("PRAGMA table_info(micro_skills)")
    skills_columns = {row[1] for row in cursor.fetchall()}
    
    if not skills_columns:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS micro_skills (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                system_prompt TEXT NOT NULL,
                max_tokens INTEGER DEFAULT 150,
                temperature REAL DEFAULT 0.7,
                params TEXT DEFAULT '[]',
                is_custom BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def reset_db() -> None:
    """Drop all tables and reinitialize (for development)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("DROP TABLE IF EXISTS cron_jobs")
        cursor.execute("DROP TABLE IF EXISTS tasks")
        cursor.execute("DROP TABLE IF EXISTS messages")
        cursor.execute("DROP TABLE IF EXISTS listings")
        cursor.execute("DROP TABLE IF EXISTS accounts")
        conn.commit()
    init_db()