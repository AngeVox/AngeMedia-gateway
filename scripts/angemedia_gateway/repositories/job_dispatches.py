"""Transactional outbox persistence, independent of any broker implementation."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import Any
from uuid import uuid4

from ..db.connection import db_connect, db_transaction
from ..helpers import now_iso
from ..job_sanitizer import sanitize_error_text, sanitized_json
from ..queue.settings import WORKER_TASK_NAME


class OutboxClaimLost(RuntimeError):
    pass


def create_job_dispatch(
    *,
    job_id: str,
    topic: str,
    payload: Any,
    available_at: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if topic != WORKER_TASK_NAME:
        raise ValueError("unsupported queue task topic")
    dispatch_id = uuid4().hex
    now = now_iso()
    payload_json = sanitized_json(payload)

    def insert(connection: sqlite3.Connection) -> dict[str, Any]:
        connection.execute(
            "INSERT INTO job_dispatches("
            "id,job_id,topic,payload_json,status,available_at,created_at,updated_at"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (dispatch_id, job_id, topic, payload_json, "pending", available_at or now, now, now),
        )
        row = connection.execute("SELECT * FROM job_dispatches WHERE id=?", (dispatch_id,)).fetchone()
        return dict(row)

    if conn is not None:
        return insert(conn)
    with closing(db_connect()) as connection:
        return insert(connection)


def get_job_dispatch(dispatch_id: str) -> dict[str, Any] | None:
    with closing(db_connect()) as conn:
        row = conn.execute("SELECT * FROM job_dispatches WHERE id=?", (dispatch_id,)).fetchone()
    return dict(row) if row else None


def list_pending_dispatches(*, limit: int = 100, available_before: str | None = None) -> list[dict[str, Any]]:
    cutoff = available_before or now_iso()
    with closing(db_connect()) as conn:
        rows = conn.execute(
            "SELECT * FROM job_dispatches WHERE status='pending' AND available_at<=? "
            "ORDER BY available_at,created_at LIMIT ?",
            (cutoff, max(1, min(int(limit), 500))),
        ).fetchall()
    return [dict(row) for row in rows]


def list_job_dispatches(job_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    with closing(db_connect()) as conn:
        rows = conn.execute(
            "SELECT id,job_id,topic,status,available_at,published_at,attempt_count,last_error,"
            "broker_message_id,created_at,updated_at FROM job_dispatches "
            "WHERE job_id=? ORDER BY created_at,id LIMIT ?",
            (job_id, max(1, min(int(limit), 500))),
        ).fetchall()
    return [dict(row) for row in rows]


def summarize_job_dispatches(job_id: str, *, conn: sqlite3.Connection) -> dict[str, Any]:
    """按同一读取快照聚合全部投递记录，最新记录不受分页上限影响。"""
    counts = conn.execute(
        "SELECT status, COUNT(*) AS total FROM job_dispatches WHERE job_id=? GROUP BY status",
        (job_id,),
    ).fetchall()
    latest = conn.execute(
        "SELECT status,last_error,created_at,updated_at FROM job_dispatches WHERE job_id=? "
        "ORDER BY created_at DESC,id DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    status_counts = {str(row["status"]): int(row["total"]) for row in counts}
    return {
        "total": sum(status_counts.values()),
        "status_counts": status_counts,
        "latest_status": latest["status"] if latest is not None else None,
        "latest_error": sanitize_error_text(latest["last_error"], limit=240) if latest is not None else None,
        "latest_created_at": latest["created_at"] if latest is not None else None,
        "latest_updated_at": latest["updated_at"] if latest is not None else None,
    }


def requeue_orphaned_published_dispatches(
    *,
    job_ids: list[str],
    limit: int = 100,
) -> dict[str, int]:
    """Recreate pending outbox rows for queued jobs whose published broker message was lost.

    This only repairs jobs that never reached a worker attempt, so it does not
    resubmit ambiguous provider work or duplicate running stages.
    """

    bounded_limit = max(1, min(int(limit), 500))
    normalized_ids = [str(job_id).strip() for job_id in job_ids if str(job_id).strip()]
    now = now_iso()
    repaired = skipped = 0
    with db_transaction(immediate=True) as conn:
        if normalized_ids:
            placeholders = ",".join("?" for _ in normalized_ids)
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE id IN ({placeholders}) AND status='queued' ORDER BY created_at LIMIT ?",
                (*normalized_ids, bounded_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY created_at LIMIT ?",
                (bounded_limit,),
            ).fetchall()
        for job in rows:
            job_id = str(job["id"])
            attempt = conn.execute(
                "SELECT 1 FROM job_attempts WHERE job_id=? LIMIT 1",
                (job_id,),
            ).fetchone()
            dispatch = conn.execute(
                "SELECT * FROM job_dispatches WHERE job_id=? AND status='published' "
                "ORDER BY published_at DESC,created_at DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            if attempt is not None or dispatch is None:
                skipped += 1
                continue
            old = dict(dispatch)
            conn.execute(
                "UPDATE job_dispatches SET status='failed',last_error=?,updated_at=?,version=version+1 "
                "WHERE id=? AND status='published'",
                ("published broker message was not consumed; requeued by admin", now, old["id"]),
            )
            create_job_dispatch(
                job_id=job_id,
                topic=str(old["topic"]),
                payload=json.loads(str(old["payload_json"] or "{}")),
                available_at=now,
                conn=conn,
            )
            repaired += 1
    return {"requeued_jobs": repaired, "skipped_jobs": skipped}


def claim_pending_dispatches(
    *,
    claim_token: str,
    claim_expires_at: str,
    limit: int = 100,
    now: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """Atomically lease due outbox rows for one future dispatcher process."""
    if not claim_token or not claim_expires_at:
        raise ValueError("claim_token and claim_expires_at are required")
    cutoff = now or now_iso()
    bounded_limit = max(1, min(int(limit), 500))
    if conn is None:
        with db_transaction(immediate=True) as tx:
            return claim_pending_dispatches(claim_token=claim_token, claim_expires_at=claim_expires_at,
                                            limit=bounded_limit, now=cutoff, conn=tx)
    ids = [
        str(row[0])
        for row in conn.execute(
            "SELECT id FROM job_dispatches WHERE "
            "((status='pending' AND available_at<=?) OR "
            "(status='publishing' AND claim_expires_at IS NOT NULL AND claim_expires_at<=?)) "
            "AND NOT EXISTS (SELECT 1 FROM job_catalog_holds h WHERE h.dispatch_id=job_dispatches.id) "
            "AND EXISTS (SELECT 1 FROM jobs WHERE jobs.id=job_dispatches.job_id "
            "AND jobs.status IN ('queued','running')) "
            "ORDER BY available_at,created_at LIMIT ?",
            (cutoff, cutoff, bounded_limit),
        ).fetchall()
    ]
    claimed: list[dict[str, Any]] = []
    for dispatch_id in ids:
        conn.execute(
            "UPDATE job_dispatches SET status='publishing',claim_token=?,claim_expires_at=?,"
            "attempt_count=attempt_count+1,updated_at=?,version=version+1 WHERE id=?",
            (claim_token, claim_expires_at, cutoff, dispatch_id),
        )
        row = conn.execute("SELECT * FROM job_dispatches WHERE id=?", (dispatch_id,)).fetchone()
        claimed.append(dict(row))
    return claimed




def mark_dispatch_published(
    dispatch_id: str,
    *,
    claim_token: str,
    broker_message_id: str | None = None,
) -> dict[str, Any]:
    now = now_iso()
    with db_transaction(immediate=True) as conn:
        cursor = conn.execute(
            "UPDATE job_dispatches SET status='published',published_at=?,broker_message_id=?,"
            "claim_token=NULL,claim_expires_at=NULL,last_error=NULL,updated_at=?,version=version+1 "
            "WHERE id=? AND status='publishing' AND claim_token=?",
            (now, sanitize_error_text(broker_message_id, limit=256), now, dispatch_id, claim_token),
        )
        if cursor.rowcount != 1:
            raise OutboxClaimLost(f"outbox claim lost: {dispatch_id}")
        row = conn.execute("SELECT * FROM job_dispatches WHERE id=?", (dispatch_id,)).fetchone()
        return dict(row)


def release_dispatch(
    dispatch_id: str,
    *,
    claim_token: str,
    error_message: str,
    available_at: str | None = None,
    terminal: bool = False,
    preclaim_exhausted: bool = False,
) -> dict[str, Any]:
    now = now_iso()
    status = "failed" if terminal else "pending"
    with db_transaction(immediate=True) as conn:
        cursor = conn.execute(
            "UPDATE job_dispatches SET status=?,available_at=?,last_error=?,"
            "claim_token=NULL,claim_expires_at=NULL,updated_at=?,version=version+1 "
            "WHERE id=? AND status='publishing' AND claim_token=?",
            (
                status, available_at or now, sanitize_error_text(error_message), now,
                dispatch_id, claim_token,
            ),
        )
        if cursor.rowcount != 1:
            raise OutboxClaimLost(f"outbox claim lost: {dispatch_id}")
        row = conn.execute("SELECT * FROM job_dispatches WHERE id=?", (dispatch_id,)).fetchone()
        if terminal and preclaim_exhausted:
            _finalize_unclaimed_dispatch(conn, dict(row), now)
        return dict(row)


def _finalize_unclaimed_dispatch(conn, dispatch, now):
    """A Local pre-claim failure is definitive only when no attempt exists."""
    from .jobs import get_job, transition_job_in_connection

    job = get_job(dispatch['job_id'], conn=conn)
    if not job:
        return
    # A completed submit remains a billable, owned upstream task. Only a
    # definitively undelivered successor can be closed here, never resubmitted.
    if (job['status'] == 'running' and job['provider'] == 'agnes_video'
            and job['stage'] in ('video_poll', 'asset_import') and job['external_task_id']):
        attempt = job['attempt_count'] + 1
        try:
            payload = json.loads(dispatch['payload_json'])
        except (ValueError, TypeError):
            return
        if (not isinstance(payload, dict) or payload.get('stage') != job['stage']
                or payload.get('attempt') != attempt or payload.get('job_id') != job['id']
                or conn.execute("SELECT 1 FROM job_attempts WHERE job_id=? AND "
                    "(attempt_number>=? OR status='running') LIMIT 1",(job['id'],attempt)).fetchone()
                or conn.execute("SELECT 1 FROM job_dispatches WHERE job_id=? AND id!=? AND "
                    "status IN ('pending','publishing','published') AND CASE WHEN json_valid(payload_json) "
                    "THEN json_extract(payload_json,'$.attempt') END>=? LIMIT 1",
                    (job['id'],dispatch['id'],attempt)).fetchone()):
            return
        transition_job_in_connection(conn, job['id'], expected_version=job['version'], status='failed',
            stage='finalize', error_code='video_followup_unresolved', error_category='queue_persistence',
            error_message='Follow-up delivery exhausted before claim; original upstream task retained.',
            human_hint='本地续办投递失败，请核对已有渠道任务；系统不会重新生成。',
            retryable=0, completed_at=now, next_retry_at='', gateway_stage=job['stage'])
        return
    if (job['status'] != 'queued' or job['attempt_count'] or job['started_at']
            or job['external_task_id'] or conn.execute(
                'SELECT 1 FROM job_attempts WHERE job_id=? LIMIT 1', (job['id'],)).fetchone()
            or conn.execute(
                "SELECT 1 FROM job_dispatches WHERE job_id=? AND id!=? "
                "AND status IN ('pending','publishing','published') LIMIT 1",
                (job['id'], dispatch['id'])).fetchone()):
        return
    transition_job_in_connection(
        conn, job['id'], expected_version=job['version'], status='failed', stage='finalize',
        error_code='local_dispatch_exhausted_before_claim', error_category='queue_persistence',
        error_message='Local delivery exhausted before the first worker claim.',
        human_hint='本地队列在领取前重试耗尽，未向渠道提交。请检查数据库后再新建任务。',
        retryable=0, completed_at=now, next_retry_at='', gateway_stage=job['stage'],
    )
