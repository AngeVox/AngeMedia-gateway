"""Bound preview/confirm/revoke for exact, database-only administrative cleanup."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import sqlite3
from contextlib import contextmanager

from ..assistant_run_access import authorize_admin_access
from ..db.connection import db_transaction
from .cleanup_scope import CleanupError, build_plan, apply_plan

PHRASES = {"jobs": "CLEAN", "retention": "CLEAN_OLD_RECORDS"}
TTL_SECONDS = 120
WORK_SECONDS = 3.0


@contextmanager
def _bounded_work(conn):
    """Interrupt long SQL and rollback before holding an open write lock indefinitely."""
    deadline = time.monotonic() + WORK_SECONDS
    conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    try:
        yield
        if time.monotonic() >= deadline:
            raise CleanupError("cleanup_scope_too_large")
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise CleanupError("cleanup_scope_too_large") from None
        raise
    finally:
        conn.set_progress_handler(None, 0)


def _digest(preview_id):
    return hashlib.sha256(preview_id.encode("ascii")).hexdigest()


def issue_preview(access, kind, selection):
    # First plan from a consistent *read* transaction. A concurrently changed
    # object will fail exact verification later, so planning need not block
    # unrelated NAS writes. Only ticket persistence takes the write lock.
    with db_transaction() as conn, _bounded_work(conn):
        authorize_admin_access(conn, access)
        plan = build_plan(conn, kind, selection)
    preview_id = secrets.token_hex(32)
    expires_at = time.time() + TTL_SECONDS
    with db_transaction(immediate=True) as conn:
        authorize_admin_access(conn, access)
        conn.execute("""
            INSERT INTO cleanup_previews(session_hash,kind,username,preview_hash,expires_at,plan_json,consumed)
            VALUES(?,?,?,?,?,?,0) ON CONFLICT(session_hash,kind) DO UPDATE SET
            username=excluded.username,preview_hash=excluded.preview_hash,expires_at=excluded.expires_at,
            plan_json=excluded.plan_json,consumed=0
        """, (access.session_hash, kind, access.username, _digest(preview_id),
              expires_at, json.dumps(plan, separators=(",", ":"))))
    public = {k: v for k, v in plan.items() if k != "digest"}
    return {**public, "preview_id": preview_id, "expires_at": expires_at,
            "requires_confirm": PHRASES[kind]}


def _pending(conn, access, kind, preview_id):
    authorize_admin_access(conn, access)
    pending = conn.execute(
        "SELECT username,preview_hash,expires_at,plan_json,consumed FROM cleanup_previews"
        " WHERE session_hash=? AND kind=?", (access.session_hash, kind)
    ).fetchone()
    if (pending is None or pending["username"] != access.username or pending["consumed"]
            or pending["expires_at"] <= time.time()
            or not hmac.compare_digest(pending["preview_hash"], _digest(preview_id))):
        raise CleanupError("cleanup_preview_unavailable")
    return pending


def _consume(conn, access, kind):
    conn.execute("UPDATE cleanup_previews SET consumed=1,plan_json='{}' WHERE session_hash=? AND kind=?",
                 (access.session_hash, kind))


def confirm_preview(access, kind, confirmation):
    if confirmation.confirm != PHRASES[kind]:
        raise CleanupError("cleanup_confirmation_required")
    with db_transaction(immediate=True) as conn, _bounded_work(conn):
        pending = _pending(conn, access, kind, confirmation.preview_id)
        # Mark the preview consumed in the same transaction as precise effects.
        # A failed transaction rolls both back, never reports partial success.
        plan = json.loads(pending["plan_json"])
        _consume(conn, access, kind)
        result = apply_plan(conn, plan)
        # A large validation/write cannot outlive the login or preview window.
        # Record-only changes are still rollbackable here.
        authorize_admin_access(conn, access)
        if time.time() >= pending["expires_at"]:
            raise CleanupError("cleanup_preview_unavailable")
    return result


def revoke_preview(access, kind, cancellation):
    with db_transaction(immediate=True) as conn:
        _pending(conn, access, kind, cancellation.preview_id)
        _consume(conn, access, kind)
