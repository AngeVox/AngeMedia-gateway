"""Pure bundled/fixture reader and validated catalog document parser."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .common import _reject_unknown_keys
from .errors import CatalogValidationError
from .parsers import _parse_models, _parse_providers
from .schema import ProviderCatalog


CATALOG_DIR = Path(__file__).resolve().parent
PROVIDERS_FILE = "providers.yaml"
MODELS_FILE = "models.yaml"
PROVIDERS_TOP_KEYS = {"providers"}
MODELS_TOP_KEYS = {"models"}


def catalog_documents(catalog_dir: Path | None = None) -> tuple[bytes, bytes]:
    base_dir = catalog_dir or CATALOG_DIR
    return (base_dir / PROVIDERS_FILE).read_bytes(), (base_dir / MODELS_FILE).read_bytes()


def load_provider_catalog(catalog_dir: Path | None = None) -> ProviderCatalog:
    return parse_catalog_documents(*catalog_documents(catalog_dir))


def parse_catalog_documents(providers_doc: bytes, models_doc: bytes) -> ProviderCatalog:
    providers_raw = _load_yaml_mapping(providers_doc, PROVIDERS_FILE, PROVIDERS_TOP_KEYS)
    models_raw = _load_yaml_mapping(models_doc, MODELS_FILE, MODELS_TOP_KEYS)
    providers = _parse_providers(providers_raw.get("providers"))
    models = _parse_models(models_raw.get("models"), providers)
    return ProviderCatalog(providers=tuple(providers), models=tuple(models))


def _load_yaml_mapping(payload: bytes, name: str, allowed_top_keys: set[str]) -> dict[str, Any]:
    data = yaml.safe_load(payload.decode("utf-8"))
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise CatalogValidationError(f"{name} must contain a mapping")
    _reject_unknown_keys(name, data, allowed_top_keys)
    return data
