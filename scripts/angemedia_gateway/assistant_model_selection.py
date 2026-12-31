"""Structured, one-turn user model choice. Never inferred from prose or granted by a tool."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field
from .providers.catalog.snapshot import CatalogSnapshotUnavailable, snapshot_for_digest, get_snapshot
from .providers.catalog.snapshot_store import selected_revision_in


class ModelSelectionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    catalog_id: str = Field(min_length=1, max_length=128, pattern=r'^[a-z0-9][a-z0-9_-]*$')
    catalog_digest: str = Field(pattern=r'^[a-f0-9]{64}$')


def model_selection(payload):
    if not isinstance(payload, dict) or 'model_selection' not in payload:
        return None
    try:
        return ModelSelection.model_validate(payload['model_selection'], strict=True)
    except ValueError:
        raise ModelSelectionError('invalid_model_selection') from None


def selected_model(selection, snapshot=None):
    if snapshot is None:
        snapshot = get_snapshot()
    if snapshot.digest != selection.catalog_digest:
        raise ModelSelectionError('model_selection_catalog_changed')
    entry = snapshot.catalog.models_by_id.get(selection.catalog_id)
    if (entry is None or not entry.selectable or entry.status == 'reserved'
            or (entry.policy and entry.policy.lifecycle == 'retired')):
        raise ModelSelectionError('invalid_model_selection')
    return entry


def selection_admission(path, selection):
    """Validate artifact outside the writer; defer denial to new admissions only.

    The persisted raw selection is part of input_json. Existing exact request-key
    replays do not rerun admission or need today's active catalog.
    """
    error = None
    try:
        selected_model(selection, snapshot_for_digest(selection.catalog_digest, path=path))
    except CatalogSnapshotUnavailable:
        error = 'model_selection_catalog_changed'
    except ModelSelectionError as exc:
        error = exc.code

    def check(conn):
        if error:
            raise ModelSelectionError(error)
        try:
            if selected_revision_in(conn).digest == selection.catalog_digest:
                return
        except CatalogSnapshotUnavailable:
            pass
        raise ModelSelectionError('model_selection_catalog_changed')
    return check
