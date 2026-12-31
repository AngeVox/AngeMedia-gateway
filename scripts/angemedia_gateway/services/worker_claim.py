"""Distinguish transient SQLite contention before a worker has claimed work."""
from __future__ import annotations

import sqlite3
from contextlib import ExitStack, contextmanager

from ..db.connection import db_transaction


class WorkerClaimBusy(RuntimeError):
    """The transaction could not even begin; no attempt or provider I/O occurred."""


@contextmanager
def worker_claim_transaction():
    # Catch only entry to the transaction. Once the body starts, neither errors
    # in its statements nor a commit failure are grounds for broker replay.
    with ExitStack() as resources:
        try:
            conn = resources.enter_context(db_transaction(immediate=True))
        except sqlite3.OperationalError as exc:
            if (getattr(exc, "sqlite_errorcode", 0) & 255) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            raise WorkerClaimBusy("worker claim temporarily blocked by SQLite") from exc
        yield conn
