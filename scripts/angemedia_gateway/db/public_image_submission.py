"""Public API replay identities survive job/asset cleanup; replies do not."""
import sqlite3


def migrate_public_image_submissions(conn: sqlite3.Connection):
    conn.execute("""CREATE TABLE public_image_submissions(
        key_hash TEXT PRIMARY KEY CHECK(length(key_hash)=64),
        intent_hash TEXT NOT NULL CHECK(length(intent_hash)=64),
        job_id TEXT NOT NULL UNIQUE CHECK(length(job_id)=32),
        created_at TEXT NOT NULL,
        delivered INTEGER NOT NULL DEFAULT 0 CHECK(delivered IN (0,1))
    )""")
    conn.execute("""CREATE TABLE public_image_replies(
        key_hash TEXT PRIMARY KEY REFERENCES public_image_submissions(key_hash),
        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        response_json TEXT NOT NULL,
        asset_digest TEXT,
        CHECK(asset_digest IS NULL OR length(asset_digest)=64)
    )""")
