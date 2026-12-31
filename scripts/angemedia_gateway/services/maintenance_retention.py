"""Safe retention cleanup for long-running Studio installations."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import sqlite3

from ..db.connection import db_transaction

CONFIRM_PHRASE = "CLEAN_OLD_RECORDS"
TERMINAL_JOB_STATUSES = ("succeeded", "failed", "canceled")


class RetentionPolicyError(ValueError):
    """Raised when a retention request is malformed or unsafe."""

    def __init__(self, code: str, field: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.field = field


def normalize_retention_request(payload: dict[str, Any] | None) -> dict[str, Any]:
    data = payload or {}
    older_than_days = _bounded_int(data.get("older_than_days", 30), "older_than_days", 1, 3650)
    limit = _bounded_int(data.get("limit", 500), "limit", 1, 5000)
    return {
        "older_than_days": older_than_days,
        "limit": limit,
        "include_jobs": bool(data.get("include_jobs", True)),
        "include_assistant_sessions": bool(data.get("include_assistant_sessions", True)),
        "cutoff": _cutoff_iso(older_than_days),
    }


def retention_preview(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    policy = normalize_retention_request(payload)
    with db_transaction() as conn:
        return _build_preview(conn, policy)


def _bounded_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise RetentionPolicyError("invalid_filter", field) from exc
    if number < minimum or number > maximum:
        raise RetentionPolicyError("invalid_filter", field)
    return number


def _cutoff_iso(older_than_days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat()


def _build_preview(conn: sqlite3.Connection, policy: dict[str, Any]) -> dict[str, Any]:
    job_ids = _candidate_job_ids(conn, policy)
    session_ids = _candidate_session_ids(conn, policy)
    return {
        "cutoff": policy["cutoff"],
        "older_than_days": policy["older_than_days"],
        "limit": policy["limit"],
        "jobs": _count_job_records(conn, job_ids),
        "assistant": _count_assistant_records(conn, session_ids),
        "media_files_deleted": 0,
        "assets_deleted": 0,
        "requires_confirm": CONFIRM_PHRASE,
    }


def _candidate_job_ids(conn: sqlite3.Connection, policy: dict[str, Any]) -> list[str]:
    if not policy["include_jobs"]:
        return []
    rows = conn.execute(
        "SELECT id FROM jobs "
        "WHERE status IN ('succeeded','failed','canceled') AND updated_at < ? "
        "ORDER BY updated_at ASC, created_at ASC, id ASC LIMIT ?",
        (policy["cutoff"], policy["limit"]),
    ).fetchall()
    return [str(row["id"]) for row in rows]


def _candidate_session_ids(conn: sqlite3.Connection, policy: dict[str, Any]) -> list[str]:
    if not policy["include_assistant_sessions"]:
        return []
    rows = conn.execute(
        "SELECT id FROM assistant_sessions s WHERE updated_at < ? "
        "AND NOT EXISTS(SELECT 1 FROM assistant_runs r WHERE r.session_id=s.id AND r.status IN ('queued','running','paused')) "
        "AND NOT EXISTS(SELECT 1 FROM assistant_session_leases l WHERE l.session_id=s.id AND l.run_id IS NOT NULL) "
        "ORDER BY updated_at ASC, created_at ASC, id ASC LIMIT ?",
        (policy["cutoff"], policy["limit"]),
    ).fetchall()
    return [str(row["id"]) for row in rows]


def _count_job_records(conn: sqlite3.Connection, job_ids: list[str]) -> dict[str, int]:
    return {
        "jobs": len(job_ids),
        "events": _count_by_ids(conn, "job_events", "job_id", job_ids),
        "attempts": _count_by_ids(conn, "job_attempts", "job_id", job_ids),
        "dispatches": _count_by_ids(conn, "job_dispatches", "job_id", job_ids),
        "assets_to_unlink": _count_by_ids(conn, "assets", "job_id", job_ids),
        "generations_to_unlink": _count_by_ids(conn, "generations", "job_id", job_ids),
    }


def _count_assistant_records(conn: sqlite3.Connection, session_ids: list[str]) -> dict[str, int]:
    return {
        "sessions": len(session_ids),
        "messages": _count_by_ids(conn, "assistant_messages", "session_id", session_ids),
        "runs": _count_by_ids(conn, "assistant_runs", "session_id", session_ids),
    }


def _delete_assistant_records(conn: sqlite3.Connection, session_ids: list[str]) -> dict[str, int]:
    if not session_ids:
        return {
            "deleted_assistant_sessions": 0,
            "deleted_assistant_messages": 0,
            "deleted_assistant_runs": 0,
        }
    return {
        "deleted_assistant_messages": _delete_by_ids(conn, "assistant_messages", "session_id", session_ids),
        "deleted_assistant_runs": _delete_by_ids(conn, "assistant_runs", "session_id", session_ids),
        "deleted_assistant_sessions": _delete_by_ids(conn, "assistant_sessions", "id", session_ids),
    }


def _count_by_ids(conn: sqlite3.Connection, table: str, column: str, ids: list[str]) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    row = conn.execute(f"SELECT COUNT(*) AS total FROM {table} WHERE {column} IN ({placeholders})", ids).fetchone()
    return int(row["total"] if row is not None else 0)


def _delete_by_ids(conn: sqlite3.Connection, table: str, column: str, ids: list[str]) -> int:
    placeholders = ",".join("?" for _ in ids)
    return int(conn.execute(f"DELETE FROM {table} WHERE {column} IN ({placeholders})", ids).rowcount)
