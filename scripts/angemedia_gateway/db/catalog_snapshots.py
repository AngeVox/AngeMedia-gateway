"""Additive schema; building or validating a catalog is never part of this writer."""
from __future__ import annotations

import sqlite3


# Columns read by this release, including continuation checks before normal dispatch.
# Shared by startup and offline inventory; neither caller should infer these from
# another DB or trust an applied marker to describe a partially restored layout.
CATALOG_COLUMNS = {
    "catalog_snapshots": {"digest", "format_version", "adapter_abi", "providers", "models"},
    "catalog_selection": {"id", "digest", "generation"},
    "job_catalog_holds": {"dispatch_id", "job_id", "digest", "stage", "attempt", "job_version",
                          "created_at", "next_check"},
    "jobs": {"catalog_digest"},
}


def missing_catalog_columns(conn):
    missing = {}
    for table, required in CATALOG_COLUMNS.items():
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if required - columns:
            missing[table] = sorted(required - columns)
    return missing


def require_catalog_schema(conn):
    missing = missing_catalog_columns(conn)
    if missing:
        names = ", ".join(f"{table}.{column}" for table, cols in missing.items() for column in cols)
        raise RuntimeError("catalog_schema_incomplete: " + names)


def migrate_catalog_snapshots(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE catalog_snapshots (
        digest TEXT PRIMARY KEY NOT NULL CHECK(length(digest)=64 AND digest NOT GLOB '*[^0-9a-f]*'),
        format_version INTEGER NOT NULL,
        adapter_abi TEXT NOT NULL,
        providers BLOB NOT NULL, models BLOB NOT NULL
    )""")
    conn.execute("""CREATE TABLE catalog_selection (
        id INTEGER PRIMARY KEY CHECK(id=1),
        digest TEXT REFERENCES catalog_snapshots(digest),
        generation INTEGER NOT NULL CHECK (
          (generation=0 AND digest IS NULL) OR (generation>0 AND digest IS NOT NULL)
        )
    )""")
    # An explicit unseeded marker distinguishes a new installation from a broken pointer.
    conn.execute("INSERT INTO catalog_selection VALUES (1,NULL,0)")
    conn.execute("""CREATE TRIGGER catalog_snapshot_immutable BEFORE UPDATE ON catalog_snapshots
                    BEGIN SELECT RAISE(ABORT, 'catalog_snapshot_immutable'); END""")
    conn.execute("""CREATE TRIGGER catalog_snapshot_retained BEFORE DELETE ON catalog_snapshots
                    BEGIN SELECT RAISE(ABORT, 'catalog_snapshot_retained'); END""")
