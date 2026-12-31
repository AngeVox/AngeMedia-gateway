"""Exact record-only cleanup plan. Never handles physical files or model actions."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..security import validate_task_id
from ..repositories.jobs import delete_job_records
from .maintenance_retention import (
    normalize_retention_request, _candidate_job_ids, _candidate_session_ids,
    _delete_assistant_records,
)


MAX_RELATED_ROWS = 25000


class CleanupError(ValueError):
    pass


Terminal = Literal["succeeded", "failed", "canceled"]


class CleanupSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_ids: list[str] = Field(min_length=1, max_length=500)
    statuses: list[Terminal] = Field(default_factory=lambda: ["succeeded", "failed", "canceled"],
                                     min_length=1, max_length=3)
    limit: int | None = Field(default=None, ge=1, le=500)

    @field_validator("job_ids")
    @classmethod
    def explicit_ids(cls, values):
        for value in values:
            validate_task_id(value)
        if len(set(values)) != len(values):
            raise ValueError("duplicate job IDs")
        return values

    @model_validator(mode="after")
    def exact_limit(self):
        if self.limit is not None and self.limit < len(self.job_ids):
            raise ValueError("limit cannot truncate selection")
        return self


class RetentionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    older_than_days: int = Field(default=30, ge=1, le=3650)
    limit: int = Field(default=500, ge=1, le=5000)
    include_jobs: bool = True
    include_assistant_sessions: bool = True


class CleanupConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    preview_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm: str = Field(max_length=32)


class CleanupCancellation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    preview_id: str = Field(pattern=r"^[a-f0-9]{64}$")


def _rows(conn, sql, ids):
    if not ids:
        return []
    if len(ids) > conn.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER):
        raise CleanupError("cleanup_scope_too_large")
    marks = ",".join("?" for _ in ids)
    return [tuple(row) for row in conn.execute(sql.format(marks), ids)]


# Capture only the IDs/relations and concurrency fields that determine this
# operation's effects. No user prompts, file paths, tokens or message bodies.
_JOB_RELATIONS = {
    "events": "SELECT id,job_id FROM job_events WHERE job_id IN ({}) ORDER BY id",
    "attempts": "SELECT id,job_id,status,completed_at FROM job_attempts WHERE job_id IN ({}) ORDER BY id",
    "dispatches": "SELECT id,job_id,status,version FROM job_dispatches WHERE job_id IN ({}) ORDER BY id",
    "assets_to_unlink": "SELECT id,job_id FROM assets WHERE job_id IN ({}) ORDER BY id",
    "generations_to_unlink": "SELECT id,job_id,updated_at FROM generations WHERE job_id IN ({}) ORDER BY id",
    "execution_grants": "SELECT job_id,action_id,version FROM assistant_action_execution_grants WHERE job_id IN ({}) ORDER BY job_id",
    "catalog_holds": "SELECT dispatch_id,job_id,job_version FROM job_catalog_holds WHERE job_id IN ({}) ORDER BY dispatch_id",
    "pollinations_receipts": "SELECT job_id,state FROM pollinations_video_receipts WHERE job_id IN ({}) ORDER BY job_id",
}

_SESSION_RELATIONS = {
    "messages": "SELECT id,session_id FROM assistant_messages WHERE session_id IN ({}) ORDER BY id",
    "runs": "SELECT id,session_id,status,event_seq FROM assistant_runs WHERE session_id IN ({}) ORDER BY id",
    "leases": "SELECT session_id,run_id,fence FROM assistant_session_leases WHERE session_id IN ({}) ORDER BY session_id",
    "owners": "SELECT session_id,username FROM assistant_session_owners WHERE session_id IN ({}) ORDER BY session_id",
    "actions_to_detach": "SELECT id,session_id,status,version FROM assistant_actions WHERE session_id IN ({}) ORDER BY id",
    "revisions_to_clear": """SELECT r.action_id,r.version FROM assistant_action_revisions r
        JOIN assistant_actions a ON a.id=r.action_id WHERE a.session_id IN ({})
        AND r.body_json IS NOT NULL ORDER BY r.action_id,r.version""",
    "run_events": """SELECT e.run_id,e.sequence FROM assistant_run_events e
        JOIN assistant_runs r ON r.id=e.run_id WHERE r.session_id IN ({}) ORDER BY e.run_id,e.sequence""",
}

_FINAL = ("succeeded", "failed", "canceled")


def snapshot(conn, job_ids, session_ids):
    # Revalidate the exact originally chosen objects; never supplement a short
    # result or repeat a relative-time eligibility query at confirmation.
    jobs = _rows(conn, "SELECT id,status,version,updated_at,created_at FROM jobs WHERE id IN ({}) ORDER BY id", job_ids)
    sessions = _rows(conn, "SELECT id,status,updated_at,created_at,access_scope FROM assistant_sessions WHERE id IN ({}) ORDER BY id", session_ids)
    if (len(jobs) != len(job_ids) or len(sessions) != len(session_ids)
            or any(row[1] not in _FINAL for row in jobs)):
        raise CleanupError("cleanup_scope_changed")
    digest = hashlib.sha256()
    def add(value):
        digest.update(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode())
        digest.update(b"\n")
    add(jobs)
    add(sessions)
    related = 0
    def relations(mapping, ids):
        nonlocal related
        counts = {}
        for name, sql in mapping.items():
            add(name)
            count = 0
            if ids:
                marks = ",".join("?" for _ in ids)
                # Bound how many relationship rows a single approval can affect.
                # LIMIT is a literal server constant, not caller input.
                for record in conn.execute(sql.format(marks) + f" LIMIT {MAX_RELATED_ROWS + 1}", ids):
                    related += 1
                    if related > MAX_RELATED_ROWS:
                        raise CleanupError("cleanup_scope_too_large")
                    row = tuple(record)
                    if ((name == "runs" and row[2] in ("queued", "running", "paused"))
                            or (name == "leases" and row[1] is not None)):
                        raise CleanupError("cleanup_active_conversation")
                    add(row)
                    count += 1
            counts[name] = count
        return counts
    counts = {"jobs": {"jobs": len(jobs), **relations(_JOB_RELATIONS, job_ids)},
              "assistant": {"sessions": len(sessions), **relations(_SESSION_RELATIONS, session_ids)},
              "assets_deleted": 0, "media_files_deleted": 0}
    return digest.hexdigest(), counts


def build_plan(conn, kind, selection):
    if kind == "jobs" and isinstance(selection, CleanupSelection):
        job_ids = sorted(selection.job_ids)
        session_ids = []
        selected = _rows(conn, "SELECT id,status FROM jobs WHERE id IN ({}) ORDER BY id", job_ids)
        if len(selected) != len(job_ids) or any(row[1] not in selection.statuses for row in selected):
            raise CleanupError("cleanup_scope_changed")
        policy = {}
    elif kind == "retention" and isinstance(selection, RetentionSelection):
        policy = normalize_retention_request(selection.model_dump())
        job_ids = sorted(_candidate_job_ids(conn, policy))
        session_ids = sorted(_candidate_session_ids(conn, policy))
    else:
        raise CleanupError("cleanup_invalid_selection")
    if not job_ids and not session_ids:
        raise CleanupError("cleanup_empty_selection")
    digest, counts = snapshot(conn, job_ids, session_ids)
    return {"job_ids": job_ids, "session_ids": session_ids, "digest": digest, **counts, **policy}


def apply_plan(conn, plan):
    if not plan["job_ids"] and not plan["session_ids"]:
        raise CleanupError("cleanup_empty_selection")
    digest, _ = snapshot(conn, plan["job_ids"], plan["session_ids"])
    if digest != plan["digest"]:
        raise CleanupError("cleanup_scope_changed")
    # Caller holds the same IMMEDIATE transaction as authorization and
    # consumption. The existing record-only helpers accept exact IDs.
    return {**delete_job_records(conn, plan["job_ids"]),
            **_delete_assistant_records(conn, plan["session_ids"]),
            "assets_deleted": 0, "media_files_deleted": 0}
