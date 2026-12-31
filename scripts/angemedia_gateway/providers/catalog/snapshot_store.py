"""Short SQLite transactions for immutable catalog payloads and one active selection."""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from ... import config as C
from ...db.connection import db_transaction
from ...db.readonly_scope import readonly_target
from .content_guard import apply_display_overlay
from .revision import (
    ADAPTER_ABI, FORMAT_VERSION, MAX_DOCUMENT_BYTES, CatalogSnapshot,
    CatalogSnapshotUnavailable, bundled_documents, bundled_snapshot, checked_snapshot, content_digest, valid_digest,
)


@dataclass(frozen=True)
class CatalogSelection:
    digest: str
    generation: int


class CatalogSelectionConflict(RuntimeError):
    """An operator changed the selector after it was read."""


def resolve_path(path=None) -> Path:
    return (readonly_target(path) or Path(path if path is not None else C.DB_FILE)).absolute()


@contextmanager
def _reader(path):
    target = resolve_path(path)
    try:
        target.stat()  # A permission/storage error is not a new installation.
    except FileNotFoundError:
        yield None
        return
    except OSError as exc:
        raise CatalogSnapshotUnavailable("catalog_store_unavailable") from exc
    try:
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as conn:
            conn.execute("PRAGMA query_only=ON")
            # Select marker and payload using one read snapshot (including first seed).
            conn.execute("BEGIN")
            try:
                yield conn
            finally:
                conn.rollback()
    except (sqlite3.Error, OSError) as exc:
        raise CatalogSnapshotUnavailable("catalog_store_unavailable") from exc


def _selector(conn):
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT digest,generation FROM catalog_selection WHERE id=1 AND typeof(id)='integer' "
                           "AND NOT EXISTS(SELECT 1 FROM catalog_selection LIMIT 1 OFFSET 1)").fetchone()
    except sqlite3.OperationalError:
        # Compatibility only for a demonstrably untouched pre-catalog database.
        known = {x[0] for x in conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('schema_migrations','catalog_snapshots','catalog_selection')"
        )}
        if not known.intersection({"catalog_snapshots","catalog_selection"}) and (
            "schema_migrations" not in known or not conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version='catalog_snapshot_store_v1'").fetchone()
        ):
            return None
        raise
    row = tuple(row) if row is not None else None
    if row is None or (row == (None, 0) and conn.execute("SELECT 1 FROM catalog_snapshots LIMIT 1").fetchone()):
        raise CatalogSnapshotUnavailable("catalog_selector_missing")
    if row != (None, 0):
        digest, generation = row
        if type(generation) is not int or generation < 1 or not valid_digest(digest):
            raise CatalogSnapshotUnavailable("catalog_selector_invalid")
    return row


def _payload(conn, digest):
    # Bound materialization even for damaged storage; metadata is checked again each read.
    row = conn.execute(
        "SELECT digest,format_version,adapter_abi,"
        "CASE WHEN length(providers)<=? THEN providers END,CASE WHEN length(models)<=? THEN models END "
        "FROM catalog_snapshots WHERE digest=?", (MAX_DOCUMENT_BYTES, MAX_DOCUMENT_BYTES, digest)
    ).fetchone()
    if row is None:
        raise CatalogSnapshotUnavailable("catalog_revision_missing")
    return tuple(row)


def checked_revision_in(conn, digest):
    """Validate a persisted row inside the caller's existing read-only DB snapshot."""
    return checked_snapshot(*_payload(conn, digest))


def selected_revision_in(conn) -> CatalogSelection:
    selected = _selector(conn)
    if selected is None or selected == (None, 0):
        raise CatalogSnapshotUnavailable("catalog_store_uninitialized")
    return CatalogSelection(*selected)


def current_selection(*, path=None) -> CatalogSelection:
    """Read selector metadata even if the active payload requires operator repair."""
    with _reader(path) as conn:
        return selected_revision_in(conn)


def read_snapshot(digest=None, *, path=None, require_selection=False) -> CatalogSnapshot:
    with _reader(path) as conn:
        selected = _selector(conn)
        if selected is None or selected == (None,0):
            # No configured selection yet: bundled data only, never invent a historical revision.
            row = None
        else:
            row = _payload(conn, selected[0] if digest is None else digest)
    if row is None:
        if digest is not None:
            raise CatalogSnapshotUnavailable("catalog_revision_missing")
        if require_selection:
            raise CatalogSnapshotUnavailable("catalog_store_uninitialized")
        return replace(bundled_snapshot(), generation=0)
    snapshot = checked_snapshot(*row)
    return replace(snapshot, generation=selected[1]) if digest is None else snapshot


def _insert(conn, snapshot, docs):
    inserted = conn.execute(
        "INSERT INTO catalog_snapshots(digest,format_version,adapter_abi,providers,models) VALUES(?,?,?,?,?) "
        "ON CONFLICT(digest) DO NOTHING", (snapshot.digest, FORMAT_VERSION, ADAPTER_ABI, *docs)
    )
    if not inserted.rowcount and _payload(conn, snapshot.digest) != (
        snapshot.digest, FORMAT_VERSION, ADAPTER_ABI, *docs
    ):
        raise CatalogSnapshotUnavailable("catalog_existing_revision_mismatch")


def ensure_catalog_initialized(*, path=None) -> None:
    # Existing selections, including local versions, are never replaced on restart.
    with _reader(path) as conn:
        selection = _selector(conn)
    if selection is None:
        raise CatalogSnapshotUnavailable("catalog_migration_required")
    if selection != (None,0):
        read_snapshot(path=path)  # warm cache outside the writer and catch corrupt current on startup
        return
    docs, snap = bundled_documents(), bundled_snapshot()
    with db_transaction(immediate=True, path=resolve_path(path)) as conn:
        if _selector(conn) == (None,0):
            _insert(conn, snap, docs)
            conn.execute("UPDATE catalog_selection SET digest=?,generation=1 WHERE id=1", (snap.digest,))


def _check_expected(before, expected_digest, expected_generation):
    if before.generation == 0:
        raise CatalogSnapshotUnavailable("catalog_migration_required")
    if before.digest != expected_digest or before.generation != expected_generation:
        raise CatalogSelectionConflict("catalog_selection_changed")


def _commit_selection(before, snap, docs, path, *, existing_only=False):
    with db_transaction(immediate=True, path=resolve_path(path)) as conn:
        if _selector(conn) != (before.digest, before.generation):
            raise CatalogSelectionConflict("catalog_selection_changed")
        if existing_only:
            # Do not restore a missing or replaced revision by re-inserting it.
            if _payload(conn, snap.digest) != (snap.digest, FORMAT_VERSION, ADAPTER_ABI, *docs):
                raise CatalogSnapshotUnavailable("catalog_existing_revision_mismatch")
        if before.digest == snap.digest:
            return replace(snap, generation=before.generation)
        if not existing_only:
            _insert(conn, snap, docs)
        conn.execute("UPDATE catalog_selection SET digest=?,generation=generation+1 WHERE id=1", (snap.digest,))
    return replace(snap, generation=before.generation + 1)


def activate_local_snapshot(overlay: bytes, *, expected_digest: str, expected_generation: int,
                            path=None) -> CatalogSnapshot:
    """Trusted local maintenance only; base is packaged, not a caller-supplied YAML or path."""
    before = read_snapshot(path=path)
    _check_expected(before, expected_digest, expected_generation)
    p, m = bundled_documents()
    docs = apply_display_overlay(overlay, bundled_providers=p, bundled_models=m)
    snap = checked_snapshot(content_digest(*docs), FORMAT_VERSION, ADAPTER_ABI, *docs)
    return _commit_selection(before, snap, docs, path)


def select_existing_snapshot(digest: str, *, expected_digest: str, expected_generation: int,
                             path=None) -> CatalogSnapshot:
    """Local rollback: repair a broken active revision only with a valid retained target."""
    before = current_selection(path=path)
    _check_expected(before, expected_digest, expected_generation)
    with _reader(path) as conn:
        if conn is None:
            raise CatalogSnapshotUnavailable("catalog_store_unavailable")
        row = _payload(conn, digest)
    snap = checked_snapshot(*row)
    return _commit_selection(before, snap, row[3:], path, existing_only=True)
