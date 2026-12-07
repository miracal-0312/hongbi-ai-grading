"""v1.1 第 4 期的数据结构：境外模型开关（T12）、学部归属的日志与用量（T14）、二次验证（T17）、成绩查看回执（T22）。"""
from __future__ import annotations


def _add(conn, table: str, cols: dict) -> None:
    have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    for c, ddl in cols.items():
        if c not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {c} {ddl}")


def migrate(conn) -> None:
    _add(conn, "schools", {"no_overseas_ai": "INTEGER DEFAULT 0"})                       # T12
    _add(conn, "llm_calls", {"region": "TEXT DEFAULT ''", "division_id": "INTEGER"})    # T12 / T14
    _add(conn, "audit_logs", {"division_id": "INTEGER"})                                # T14
    _add(conn, "users", {"totp_secret": "TEXT DEFAULT ''", "totp_pending_secret": "TEXT DEFAULT ''",
                         "totp_enabled": "INTEGER DEFAULT 0",   # T17
                         "totp_recovery": "TEXT DEFAULT '[]'", "totp_bound_at": "REAL",
                         "totp_last_step": "INTEGER DEFAULT 0"})
    _add(conn, "submissions", {"parent_read_at": "REAL DEFAULT 0", "parent_read_by": "INTEGER"})  # T22
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS score_view_reminders (
        id INTEGER PRIMARY KEY, exam_id INTEGER, class_id INTEGER, sent_by INTEGER, day TEXT, sent_at REAL, n INTEGER,
        UNIQUE (exam_id, class_id, day));
    CREATE INDEX IF NOT EXISTS idx_llm_division ON llm_calls(school_id, division_id);
    CREATE INDEX IF NOT EXISTS idx_audit_division ON audit_logs(school_id, division_id);
    """)
