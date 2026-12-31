"""Hold a particular stage when its immutable catalog cannot be proved; never reroute it."""
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager
from datetime import datetime, timedelta
from functools import wraps
import json

from starlette.concurrency import run_in_threadpool

from .worker_claim import worker_claim_transaction
from ..db.connection import db_connect, db_transaction
from ..helpers import now_iso
from ..providers.catalog.snapshot import (
    LEGACY_V5_DIGEST, CatalogSnapshotUnavailable, catalog_scope, get_snapshot, snapshot_for_digest,
)
from ..queue.contracts import QueueDispatchEnvelope
from ..queue.settings import WORKER_TASK_NAME
from ..repositories.job_events import append_job_event

MISSING = "catalog_snapshot_unavailable"
_HINT = "原任务的渠道目录暂不可用。请恢复对应版本，不要重新提交。"


class JobCatalogUnavailable(RuntimeError):
    """A durable worker cannot verify its bound catalog before execution."""


def job_digest(job):
    # A NULL marks the pre-pin contract, not the currently selected release.
    value = job.get("catalog_digest")
    return LEGACY_V5_DIGEST if value is None else value


@contextmanager
def job_catalog_scope(job):
    with ExitStack() as stack:
        try:
            stack.enter_context(catalog_scope(job_digest(job)))
            get_snapshot()  # Validate before claiming, contacting, polling or retrieving.
        except CatalogSnapshotUnavailable as exc:
            raise JobCatalogUnavailable(MISSING) from exc
        yield  # Never reinterpret exceptions from a handler that has already started.


@asynccontextmanager
async def async_job_catalog_scope(job):
    with catalog_scope(job_digest(job)):
        # Warm the shared request holder off the API loop, including slow NAS DB reads.
        await run_in_threadpool(get_snapshot)
        yield


def _eligible(conn, dispatch_id, job_id, stage, attempt, digest, version):
    row = conn.execute("""SELECT j.kind,j.stage,j.status,j.version,j.catalog_digest,j.payload_schema_version,
                          d.topic,d.payload_json,d.status AS dispatch_status
                          FROM jobs j JOIN job_dispatches d ON d.job_id=j.id
                          WHERE j.id=? AND d.id=?""", (job_id,dispatch_id)).fetchone()
    if not row or row["version"] != version or row["stage"] != stage or row["status"] not in {"queued","running"}:
        return False
    if row["topic"] != WORKER_TASK_NAME or row["dispatch_status"] not in {"pending","publishing","published"}:
        return False
    if (row["catalog_digest"] if row["catalog_digest"] is not None else LEGACY_V5_DIGEST) != digest:
        return False
    expected = QueueDispatchEnvelope(job_id, row["kind"], stage, row["payload_schema_version"], attempt)
    try:
        return json.loads(row["payload_json"]) == expected.as_dict()
    except (ValueError,TypeError):
        return False


def hold_message(message, job):
    """Keep original identity and outbox row; a failed lookup is not a provider attempt."""
    digest = job_digest(job)
    with worker_claim_transaction() as conn:
        if not _eligible(conn, message.dispatch_id, message.job_id, message.stage, message.attempt, digest, job["version"]):
            return
        added = conn.execute("""INSERT OR IGNORE INTO job_catalog_holds
            (dispatch_id,job_id,digest,stage,attempt,job_version,created_at) VALUES(?,?,?,?,?,?,?)""",
            (message.dispatch_id,message.job_id,digest,message.stage,message.attempt,job["version"],now_iso())).rowcount
        if added:
            # A prior diagnostic may be a v5 recovery flag. Never overwrite that evidence.
            conn.execute("""UPDATE jobs SET error_code=?,human_hint=?,retryable=0
                            WHERE id=? AND COALESCE(error_code,'')=''""", (MISSING,_HINT,message.job_id))
            append_job_event(message.job_id,"catalog_snapshot_unavailable",{"dispatch_id":message.dispatch_id},
                             stage=message.stage,conn=conn)


def catalog_request(func):
    """Internal callers, like HTTP callers, bind one version before planning and sending."""
    @wraps(func)
    async def wrapped(*args, **kwargs):
        with catalog_scope():
            await run_in_threadpool(get_snapshot)
            return await func(*args, **kwargs)
    return wrapped


def _busy(conn, dispatch, job, stage, attempt, now):
    # Do not steal the dispatcher's lease or a running worker's ordinary lease.
    row = conn.execute("""SELECT d.status,d.claim_expires_at,j.claim_expires_at
        FROM job_dispatches d JOIN jobs j ON j.id=d.job_id WHERE d.id=?""",(dispatch,)).fetchone()
    def future(value):
        if not value:
            return False
        try:
            return datetime.fromisoformat(value) > datetime.fromisoformat(now)
        except (ValueError,TypeError):
            return True  # Unreadable lease: require repair, never dispatch speculatively.
    if (row[0]=="publishing" and future(row[1])) or future(row[2]):
        return True
    other = conn.execute("""SELECT attempt_number,stage,detail_json FROM job_attempts
        WHERE job_id=? AND status='running'""",(job,)).fetchall()
    if any(a[0]!=attempt or a[1]!=stage for a in other):
        return True
    if other and stage=="image_generate":
        # Async image and layer workers also use their own original submit watchdog.
        try:
            deadline = json.loads(other[0][2] or "{}").get("submit_deadline")
        except (TypeError,ValueError,AttributeError):
            return True
        if not deadline:
            receipt = conn.execute("SELECT deadline FROM image_layer_receipts WHERE job_id=?",(job,)).fetchone()
            deadline = receipt[0] if receipt else None
        if not deadline or future(deadline):
            return True
    return False


def resume_catalog_holds(*, limit, now):
    """Only resume original held envelopes, after revalidating the exact restored data outside a write lock."""
    with closing(db_connect()) as conn:
        rows = conn.execute("""SELECT h.* FROM job_catalog_holds h
            JOIN catalog_snapshots c ON c.digest=h.digest
            WHERE h.next_check<=? OR EXISTS (SELECT 1 FROM jobs j WHERE j.id=h.job_id AND j.version!=h.job_version)
            ORDER BY h.next_check,h.created_at,h.dispatch_id LIMIT ?""",
            (now, max(1,min(500,int(limit))))).fetchall()
    checked = {}
    recheck = (datetime.fromisoformat(now) + timedelta(seconds=30)).isoformat()
    for held in rows:
        digest = held["digest"]
        if digest not in checked:
            try:
                snapshot_for_digest(digest)
            except CatalogSnapshotUnavailable:
                checked[digest] = False
            else:
                checked[digest] = True
        dispatch, job, stage, attempt = (held[k] for k in ("dispatch_id","job_id","stage","attempt"))
        with db_transaction(immediate=True) as conn:
            if not conn.execute("SELECT 1 FROM job_catalog_holds WHERE dispatch_id=?", (dispatch,)).fetchone():
                continue
            if not _eligible(conn,dispatch,job,stage,attempt,digest,held["job_version"]):
                conn.execute("DELETE FROM job_catalog_holds WHERE dispatch_id=?",(dispatch,))
                continue
            if not checked[digest] or _busy(conn,dispatch,job,stage,attempt,now):
                # Do not let a corrupt revision or a live lease starve restored jobs behind it.
                conn.execute("UPDATE job_catalog_holds SET next_check=? WHERE dispatch_id=?",(recheck,dispatch))
                continue
            conn.execute("DELETE FROM job_catalog_holds WHERE dispatch_id=?",(dispatch,))
            # Never create a new envelope, lease, attempt number, or submission. A
            # duplicate re-enters WorkerRuntime's existing receipt-only duplicate path.
            conn.execute("""UPDATE job_dispatches SET status='pending',available_at=?,claim_token=NULL,
                claim_expires_at=NULL,broker_message_id=NULL,published_at=NULL,updated_at=?,version=version+1
                WHERE id=?""", (now,now,dispatch))
            conn.execute("UPDATE jobs SET error_code=NULL,human_hint=NULL WHERE id=? AND error_code=?", (job,MISSING))
            append_job_event(job,"catalog_snapshot_restored",{"dispatch_id":dispatch},stage=stage,conn=conn)
