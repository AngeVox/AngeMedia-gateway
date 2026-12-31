"""Bind recoverable video files to the local job, originating connection and receipt."""
from __future__ import annotations

import json
import re
from contextlib import closing

from .. import config as C
from ..db.connection import db_connect
from ..repositories.video_job_origins import VideoOriginRejected, external_task_digest
from ..security import validate_provider_external_id


def video_storage_id(job, task_id, *, conn=None):
    if conn is None:
        with closing(db_connect()) as connection:
            return video_storage_id(job, task_id, conn=connection)
    task_id = validate_provider_external_id(task_id)
    if task_id != job.get("external_task_id"):
        raise VideoOriginRejected("video_origin_task_changed")
    rows = conn.execute(
        "SELECT j.id,o.connection_digest,o.external_task_digest FROM jobs j "
        "LEFT JOIN video_job_origins o ON o.job_id=j.id "
        "WHERE j.kind='video' AND j.provider=? AND j.external_task_id=?",
        (job["provider"], task_id),
    ).fetchall()
    owner = next((r for r in rows if r["id"] == job["id"]), None)
    if owner is None or (owner["connection_digest"] and owner["external_task_digest"] != external_task_digest(task_id)):
        raise VideoOriginRejected("video_origin_task_changed")
    digest = external_task_digest(task_id)
    prior = conn.execute("SELECT 1 FROM video_job_origins WHERE external_task_digest=? AND job_id!=? "
                         "AND (? IS NULL OR connection_digest=?) LIMIT 1",
                         (digest, job["id"], owner["connection_digest"], owner["connection_digest"])).fetchone()
    if prior:
        # The receipt ledger survives cleanup; deleting a job cannot release its ID.
        raise VideoOriginRejected("video_task_identity_ambiguous")
    # A poll identified solely by a reused ID on the same connection cannot
    # distinguish the two submissions. Do not attribute its bytes to either.
    if any(r["id"] != job["id"] and (not r["connection_digest"] or not owner["connection_digest"]
           or r["connection_digest"] == owner["connection_digest"]) for r in rows):
        raise VideoOriginRejected("video_task_identity_ambiguous")
    return json.dumps([job["id"], job["provider"], owner["connection_digest"], task_id], separators=(",", ":"))


_SCOPED_NAME = re.compile(r"video-agnes-[a-f0-9]{64}\.(?:mp4|webm|mov|mkv)", re.IGNORECASE)


def visible_video_output(path, *, registered_names=None):
    """A scoped file can precede its SQLite commit. Do not advertise it yet."""
    if not _SCOPED_NAME.fullmatch(path.name):
        return True
    if path.is_symlink() or path.parent.resolve() != C.OUTPUT_DIR.resolve():
        return False
    if registered_names is not None:
        return path.name in registered_names
    return is_registered_video_output(path.name)


def is_registered_video_output(relative):
    """File management also serves loose files; only a registered work is a delivery."""
    with closing(db_connect()) as conn:
        return conn.execute("SELECT 1 FROM assets WHERE storage_area='output' AND relative_path=? "
                            "AND media_type='video' AND source='generated'", (relative,)).fetchone() is not None


def registered_video_outputs():
    with closing(db_connect()) as conn:
        return {row[0] for row in conn.execute("SELECT relative_path FROM assets WHERE storage_area='output' "
                                              "AND media_type='video' AND source='generated'")}
