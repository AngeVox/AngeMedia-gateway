"""Immutable catalog identity and bounded, process-local parsing cache."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from struct import pack

import yaml

from . import loader
from .errors import CatalogValidationError
from .immutability import freeze
from .schema import ProviderCatalog

FORMAT_VERSION = 1
ADAPTER_ABI = "adapter-v1"
LEGACY_V5_DIGEST = "f0debbd436fe888340c6b801cbb8f145b6a7f11d63c1ee329071436d63edef52"
MAX_DOCUMENT_BYTES = 512 * 1024


class CatalogSnapshotUnavailable(RuntimeError):
    """Catalog cannot be used safely; never select a different model as fallback."""


@dataclass(frozen=True)
class CatalogSnapshot:
    digest: str
    catalog: ProviderCatalog
    adapter_abi: str = ADAPTER_ABI
    generation: int | None = None


def valid_digest(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def content_digest(providers: bytes, models: bytes) -> str:
    h = sha256(f"AngeMedia/catalog-snapshot/v{FORMAT_VERSION}/{ADAPTER_ABI}\0".encode("ascii"))
    for data in (providers, models):
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_DOCUMENT_BYTES:
            raise CatalogSnapshotUnavailable("catalog_document_invalid")
        h.update(pack(">Q", len(data)))
        h.update(data)
    return h.hexdigest()


@lru_cache(maxsize=8)
def _parse_checked(digest: str, providers: bytes, models: bytes) -> CatalogSnapshot:
    try:
        catalog = freeze(loader.parse_catalog_documents(providers, models))
    except (CatalogValidationError, UnicodeError, yaml.YAMLError) as exc:
        raise CatalogSnapshotUnavailable("catalog_document_invalid") from exc
    return CatalogSnapshot(digest=digest, catalog=catalog)


def checked_snapshot(digest, fmt, abi, providers, models) -> CatalogSnapshot:
    if fmt != FORMAT_VERSION or abi != ADAPTER_ABI:
        raise CatalogSnapshotUnavailable("catalog_revision_incompatible")
    if content_digest(providers, models) != digest:
        raise CatalogSnapshotUnavailable("catalog_digest_mismatch")
    return _parse_checked(digest, providers, models)


@lru_cache(maxsize=1)
def bundled_documents() -> tuple[bytes, bytes]:
    # These are packaged assets; mutable operator directories are not part of the contract.
    return loader.catalog_documents()


def bundled_snapshot() -> CatalogSnapshot:
    docs = bundled_documents()
    return checked_snapshot(content_digest(*docs), FORMAT_VERSION, ADAPTER_ABI, *docs)
