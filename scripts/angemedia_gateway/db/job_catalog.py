"""A catalog pin is provenance, not a new user submission or a change to its payload."""

def migrate_job_catalog_pins(conn):
    if "catalog_digest" not in {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}:
        conn.execute("""ALTER TABLE jobs ADD COLUMN catalog_digest TEXT
            CHECK(catalog_digest IS NULL OR (length(catalog_digest)=64 AND catalog_digest NOT GLOB '*[^0-9a-f]*'))""")
    conn.execute("""CREATE TRIGGER IF NOT EXISTS job_catalog_pin_immutable
        BEFORE UPDATE OF catalog_digest ON jobs WHEN NEW.catalog_digest IS NOT OLD.catalog_digest
        BEGIN SELECT RAISE(ABORT,'job_catalog_pin_immutable'); END""")
    conn.execute("""CREATE TABLE IF NOT EXISTS job_catalog_holds (
        dispatch_id TEXT PRIMARY KEY REFERENCES job_dispatches(id) ON DELETE CASCADE,
        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        digest TEXT NOT NULL, stage TEXT NOT NULL, attempt INTEGER NOT NULL,
        job_version INTEGER NOT NULL, created_at TEXT NOT NULL, next_check TEXT NOT NULL DEFAULT ''
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_catalog_hold_check ON job_catalog_holds(next_check,created_at)")
