"""Per-request SQLite connection plus schema init and small settings helpers."""
import json
import os
import sqlite3
from importlib import resources

from flask import current_app, g


def connect(path: str) -> sqlite3.Connection:
    new_file = not os.path.exists(path)
    if new_file:
        # Create with 600 before SQLite touches it.
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
    conn = sqlite3.connect(path, timeout=5, detect_types=0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["CC"].DB_PATH)
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Migrations for databases created by an older schema.sql: (table, column that must exist, DDL).
# Each DDL runs only when the column is missing, so init-db stays idempotent.
MIGRATIONS = (
    ("tasks", "recur_day", "ALTER TABLE tasks ADD COLUMN recur_day INTEGER CHECK (recur_day BETWEEN 1 AND 31)"),
    ("transactions", "provider_category", "ALTER TABLE transactions RENAME COLUMN teller_category TO provider_category"),
    ("enrollments", "provider", "ALTER TABLE enrollments ADD COLUMN provider TEXT NOT NULL DEFAULT 'teller' "
                                "CHECK (provider IN ('plaid','teller'))"),
    ("enrollments", "sync_cursor", "ALTER TABLE enrollments ADD COLUMN sync_cursor TEXT"),
    ("accounts", "credit_limit", "ALTER TABLE accounts ADD COLUMN credit_limit REAL"),
    ("accounts", "apr_auto", "ALTER TABLE accounts ADD COLUMN apr_auto REAL"),
    ("accounts", "min_payment_auto", "ALTER TABLE accounts ADD COLUMN min_payment_auto REAL"),
    ("accounts", "due_day_auto", "ALTER TABLE accounts ADD COLUMN due_day_auto INTEGER"),
)


def init_schema(conn: sqlite3.Connection) -> None:
    sql = resources.files("app").joinpath("schema.sql").read_text()
    conn.executescript(sql)
    for table, column, ddl in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(ddl)
    conn.commit()


def seed_defaults(conn: sqlite3.Connection) -> None:
    """Non-personal seeds only. Safe to run repeatedly."""
    from . import constants as C
    from .services import tasks as task_svc

    for i, (name, tier) in enumerate(C.SEED_AREAS):
        conn.execute("INSERT OR IGNORE INTO areas(name, tier, sort) VALUES (?,?,?)", (name, tier, i))
    for pattern, cat in C.DEFAULT_MERCHANT_RULES:
        conn.execute("INSERT OR IGNORE INTO merchant_rules(pattern, category) VALUES (?,?)", (pattern, cat))
    defaults = {
        "session_version": "1",
        "totp_last_step": "0",
        "budget_allocations": json.dumps({k: 0 for k, _ in C.ALLOCATION_KEYS}),
        "payroll_match": "",
        "paycheck_min": "0",
        "ef_goal": "0",
        "brief_rules": json.dumps(C.DEFAULT_BRIEF_RULES),
    }
    for k, v in defaults.items():
        conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?,?)", (k, v))
    if not conn.execute("SELECT 1 FROM settings WHERE key='seeded_credit_task'").fetchone():
        task_svc.seed_credit_score_task(conn)
        conn.execute("INSERT INTO settings(key, value) VALUES ('seeded_credit_task','1')")
    conn.commit()


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row and row["value"] is not None else default


def set_setting(conn, key, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_json_setting(conn, key, default):
    raw = get_setting(conn, key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def log_job(conn, job: str, started_at: str, finished_at: str, ok: bool, message: str) -> None:
    """message must contain counts and error codes only."""
    conn.execute(
        "INSERT INTO sync_log(job, started_at, finished_at, ok, message) VALUES (?,?,?,?,?)",
        (job, started_at, finished_at, 1 if ok else 0, message[:500]),
    )
    conn.commit()
