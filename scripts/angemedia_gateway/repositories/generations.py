"""Generated media history repository."""
from __future__ import annotations

import uuid
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..db.connection import db_connect, db_transaction
from ..helpers import first_result_url, now_iso
from ..job_sanitizer import sanitize_error_text, sanitized_json


def record_generation(
    media_type: str,
    prompt: str,
    enhanced_prompt: str | None,
    model: str | None,
    status: str,
    result: dict[str, Any],
    task_id: str | None = None,
    provider: str | None = None,
    request_model: str | None = None,
    input_mode: str | None = None,
    duration_ms: int = 0,
    started_at: str | None = None,
    job_id: str | None = None,
    conn: sqlite3.Connection | None = None,
    direct_result: bool = False,
) -> str:
    record_id = uuid.uuid4().hex
    result_url, remote_url, local_path = first_result_url(result)
    if job_id and not direct_result:
        parsed = urlparse(result_url)
        result_url = (
            parsed.path
            if not parsed.query and not parsed.fragment and parsed.path.startswith("/generated/")
            else ""
        )
        remote_url = ""
        prompt = sanitize_error_text(prompt, limit=8000) or ""
    completed_at = now_iso()
    started_at = started_at or completed_at
    def write(connection: sqlite3.Connection) -> str:
        if job_id:
            existing = connection.execute(
                "SELECT id,status FROM generations WHERE job_id=?", (job_id,)
            ).fetchone()
            if existing is not None:
                if direct_result and status == 'running' and existing['status'] in {'completed','succeeded','success','done'}:
                    # An old accepted-only history may have been prematurely finalized.
                    # An authoritative refresh of its still-active job can correct it.
                    connection.execute("UPDATE generations SET status='running',result_url='',remote_url='',"
                                       "local_path='',raw_json=?,completed_at=NULL,updated_at=? WHERE id=? "
                                       "AND EXISTS(SELECT 1 FROM jobs WHERE id=? AND status='running')",
                                       (sanitized_json(result), completed_at, existing['id'], job_id))
                if direct_result and status in {'completed','succeeded','success','done','failed','error','cancelled','canceled'}:
                    # 原history_id只向终态推进；远端已完成的记录可补上首次保存的本地作品。
                    connection.execute('UPDATE generations SET status=?,result_url=?,remote_url=?,local_path=?,raw_json=?, '
                        'duration_ms=?,updated_at=?,completed_at=? WHERE id=? AND (status NOT IN '
                        "('completed','succeeded','success','done','failed','error','cancelled','canceled') "
                        "OR (status IN ('completed','succeeded','success','done') "
                        "AND ? IN ('completed','succeeded','success','done') AND COALESCE(local_path,'')='' AND ?<>''))",
                        (status,result_url,remote_url,local_path,sanitized_json(result),int(duration_ms or 0),
                         completed_at,completed_at,existing['id'],status,local_path))
                return str(existing["id"])
        stored_result = _queued_result_summary(result) if job_id and not direct_result else result
        try:
            connection.execute(
                """
                INSERT INTO generations(
                    id, media_type, prompt, enhanced_prompt, model, status,
                    result_url, remote_url, local_path, task_id, job_id, raw_json, created_at, updated_at,
                    provider, request_model, input_mode, duration_ms, started_at, completed_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    record_id, media_type, prompt, enhanced_prompt, model, status,
                    result_url, remote_url, local_path, task_id, job_id,
                    sanitized_json(stored_result), completed_at, completed_at,
                    provider, request_model, input_mode, int(duration_ms or 0), started_at,
                    (None if media_type == 'video' and direct_result and status not in
                     {'completed','succeeded','success','done','failed','error','cancelled','canceled'} else completed_at),
                ),
            )
        except sqlite3.IntegrityError:
            if not job_id:
                raise
            existing = connection.execute(
                "SELECT id FROM generations WHERE job_id=?", (job_id,)
            ).fetchone()
            if existing is None:
                raise
            return str(existing["id"])
        return record_id

    if conn is not None:
        return write(conn)
    with closing(db_connect()) as connection:
        return write(connection)


def _queued_result_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Persist only controlled asset identities for worker-owned generations."""
    items: list[dict[str, str]] = []
    data = result.get("data")
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            value = str(item.get("url") or "")
            parsed = urlparse(value)
            if not parsed.query and not parsed.fragment and parsed.path.startswith("/generated/"):
                items.append({"url": parsed.path})
    return {
        "data": items,
        "provider": result.get("provider", ""),
        "model": result.get("model", ""),
        "duration_ms": result.get("duration_ms", 0),
    }


def list_generation_files() -> list[dict[str, Any]]:
    with closing(db_connect()) as conn:
        rows = conn.execute("SELECT result_url, remote_url, local_path FROM generations").fetchall()
    return [dict(row) for row in rows]


def get_generation_by_job_id(job_id: str) -> dict[str, Any] | None:
    with closing(db_connect()) as conn:
        row = conn.execute(
            """
            SELECT id,media_type,status,result_url,task_id,created_at,updated_at,
                   provider,request_model,input_mode,duration_ms,started_at,completed_at
            FROM generations WHERE job_id=? ORDER BY created_at DESC LIMIT 1
            """,
            (job_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def get_generations_by_job_ids(job_ids: list[str], *, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """在已有快照内批量取生成记录；每个任务沿原规则选择最新一条。"""
    if not job_ids:
        return {}
    placeholders = ','.join('?' for _ in job_ids)
    rows = conn.execute('SELECT job_id,id,media_type,status,result_url,task_id,created_at,updated_at,'
        'provider,request_model,input_mode,duration_ms,started_at,completed_at FROM generations '
        f'WHERE job_id IN ({placeholders}) ORDER BY created_at DESC,id DESC', job_ids).fetchall()
    result = {}
    for row in rows:
        result.setdefault(row['job_id'], dict(row))
    return result


def generation_metadata_by_filename() -> dict[str, dict[str, Any]]:
    """Index latest generation metadata by local filename."""

    with closing(db_connect()) as conn:
        rows = conn.execute(
            """
            SELECT media_type, prompt, model, provider, request_model, input_mode, duration_ms,
                   status, result_url, local_path, task_id, created_at, updated_at
            FROM generations
            WHERE local_path IS NOT NULL AND local_path != ''
            ORDER BY created_at DESC
            """
        ).fetchall()
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        path = str(row["local_path"] or "")
        filename = Path(path).name if path else ""
        if not filename or filename in indexed:
            continue
        item = dict(row)
        item["filename"] = filename
        indexed[filename] = item
    return indexed


def clear_generations() -> None:
    with closing(db_connect()) as conn:
        conn.execute("DELETE FROM generations")


def delete_generation_records_for_file(local_path: str, result_url: str = "") -> int:
    with closing(db_connect()) as conn:
        cur = conn.execute(
            "DELETE FROM generations WHERE local_path = ? OR result_url = ?",
            (local_path, result_url),
        )
    return int(cur.rowcount or 0)


def clear_generations_and_collect_files() -> list[str]:
    """Collect local paths and clear generation history in one transaction."""

    with db_transaction(immediate=True) as conn:
        rows = conn.execute("SELECT local_path FROM generations WHERE local_path IS NOT NULL AND local_path != ''").fetchall()
        paths = [str(row["local_path"]) for row in rows]
        conn.execute("DELETE FROM generations")
        return paths


def known_generated_local_paths() -> set[str]:
    with closing(db_connect()) as conn:
        rows = conn.execute("SELECT local_path FROM generations WHERE local_path IS NOT NULL AND local_path != ''").fetchall()
    return {str(row["local_path"]) for row in rows}
