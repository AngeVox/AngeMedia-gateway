"""One live, short-lived cleanup preview per authenticated session and operation."""
import sqlite3


def migrate_cleanup_previews(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE cleanup_previews (
            session_hash TEXT NOT NULL REFERENCES admin_sessions(session_hash) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('jobs','retention')),
            username TEXT NOT NULL,
            preview_hash TEXT NOT NULL,
            expires_at REAL NOT NULL,
            plan_json TEXT NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0 CHECK(consumed IN (0,1)),
            PRIMARY KEY(session_hash,kind)
        )
    """)


def migrate_cleanup_scope_indexes(conn: sqlite3.Connection) -> None:
    # Existing installations did not index these reverse relationships. Both
    # exact validation and record unlinking must avoid unrelated table scans.
    for ddl in (
        "CREATE INDEX IF NOT EXISTS idx_cleanup_assets_job ON assets(job_id,id)",
        "CREATE INDEX IF NOT EXISTS idx_cleanup_generations_job ON generations(job_id,id)",
        "CREATE INDEX IF NOT EXISTS idx_cleanup_holds_job ON job_catalog_holds(job_id,dispatch_id)",
        "CREATE INDEX IF NOT EXISTS idx_cleanup_terminal_jobs ON jobs(updated_at,created_at,id) "
        "WHERE status IN ('succeeded','failed','canceled')",
        "CREATE INDEX IF NOT EXISTS idx_cleanup_sessions ON assistant_sessions(updated_at,created_at,id)",
    ):
        conn.execute(ddl)
