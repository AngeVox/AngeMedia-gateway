"""Poll durable assistant state without treating a temporary SQLite writer as a dead service."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable

LOGGER = logging.getLogger(__name__)


def is_sqlite_contention(exc: sqlite3.OperationalError) -> bool:
    # Extended SQLite result codes carry the primary result in their low byte.
    return (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


async def poll_recovery(scan: Callable[[], Awaitable[object]], stop: asyncio.Event, interval: float):
    """Retry only the recovery scan, never an engine call or an entire business operation."""
    backoff = 0.0
    while not stop.is_set():
        try:
            await scan()
        except sqlite3.OperationalError as exc:
            if not is_sqlite_contention(exc):
                raise
            if not backoff:
                LOGGER.warning("助手恢复扫描遇到 SQLite 写锁，将自动重试")
            backoff = min(30.0, max(0.1, backoff * 2, interval))
        else:
            if backoff:
                LOGGER.info("助手恢复扫描已恢复")
            backoff = 0.0
        try:
            await asyncio.wait_for(stop.wait(), backoff or interval)
        except asyncio.TimeoutError:
            pass
