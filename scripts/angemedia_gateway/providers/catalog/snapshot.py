"""One catalog revision per request or job, using local immutable SQLite snapshots."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

from .revision import LEGACY_V5_DIGEST, CatalogSnapshot, CatalogSnapshotUnavailable, bundled_snapshot, valid_digest
from .schema import ProviderCatalog
from .snapshot_store import (
    CatalogSelectionConflict, activate_local_snapshot, ensure_catalog_initialized, read_snapshot, resolve_path,
    CatalogSelection, current_selection, select_existing_snapshot,
)


@dataclass
class _Scope:
    digest: str | None
    path: Path
    snapshot: CatalogSnapshot | None = None
    lock: Lock = field(default_factory=Lock)


_scope: ContextVar[_Scope | None] = ContextVar("angemedia_catalog_scope", default=None)


def current_snapshot(*, path=None) -> CatalogSnapshot:
    """Fetch the latest active revision; never memoize a process-wide current pointer."""
    return read_snapshot(path=path)


def snapshot_for_digest(digest: str, *, path=None) -> CatalogSnapshot:
    if not valid_digest(digest):
        raise CatalogSnapshotUnavailable("catalog_digest_invalid")
    return read_snapshot(digest, path=path)


@contextmanager
def catalog_scope(digest: str | None = None, *, path=None):
    """Lazy request/job scope. An explicit historical pin can override an outer active request."""
    parent = _scope.get()
    target = parent.path if path is None and parent else resolve_path(path)
    if parent and parent.path == target and (digest is None or parent.digest == digest):
        yield
        return
    token = _scope.set(_Scope(digest, target))
    try:
        yield
    finally:
        _scope.reset(token)


def get_snapshot(*, path=None) -> CatalogSnapshot:
    """Effective operation snapshot; threadpool copies of a context share its lazy binding."""
    scope = _scope.get()
    if scope is None:
        return current_snapshot(path=path)
    if path is not None and resolve_path(path) != scope.path:
        raise CatalogSnapshotUnavailable("catalog_scope_database_mismatch")
    if scope.snapshot is None:
        with scope.lock:
            if scope.snapshot is None:
                scope.snapshot = (snapshot_for_digest(scope.digest, path=scope.path) if scope.digest is not None
                                  else read_snapshot(path=scope.path, require_selection=True))
    return scope.snapshot


def get_catalog(*, path=None) -> ProviderCatalog:
    return get_snapshot(path=path).catalog
