"""Bounded, local-only display metadata. Provider protocols remain application code.

The caller supplies the trusted application bundle, never an administrator-supplied
YAML, archive, path or URL. Updates are complete overlays against that bundle, not
patches against a previously activated overlay. No network or configuration access.
"""
from __future__ import annotations

import json
import unicodedata

import yaml
from yaml.nodes import MappingNode, SequenceNode

from .errors import CatalogValidationError

MAX_OVERLAY_BYTES = 32 * 1024
_MAX_BUNDLE_BYTES = 1024 * 1024
_MAX_LABEL_CHARS = 128
_MAX_EDITS = 256
_LABEL_PUNCTUATION = frozenset(" -_.:/+()·，。（）")


def _invalid(message: str) -> CatalogValidationError:
    # Never echo untrusted labels, arbitrary property names, paths or document bodies.
    return CatalogValidationError("catalog display overlay: " + message)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _invalid("duplicate JSON key")
        result[key] = value
    return result


def _valid_label(value) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= _MAX_LABEL_CHARS and value == value.strip()
        and any(unicodedata.category(char)[0] in {"L", "N"} for char in value)
        and all(unicodedata.category(char)[0] in {"L", "M", "N"} or char in _LABEL_PUNCTUATION for char in value)
    )


def _edits(raw: bytes) -> dict:
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_OVERLAY_BYTES:
        raise _invalid("expected bounded UTF-8 JSON bytes")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError, RecursionError):
        raise _invalid("invalid or duplicate JSON") from None
    if not isinstance(data, dict) or set(data) - {"schema_version", "providers", "models"}:
        raise _invalid("unknown field or document type")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise _invalid("unsupported schema version")
    groups = {key: data.get(key, {}) for key in ("providers", "models")}
    if not any(key in data for key in groups):
        raise _invalid("expected providers or models map")
    if not all(isinstance(group, dict) for group in groups.values()) or sum(map(len, groups.values())) > _MAX_EDITS:
        raise _invalid("invalid number or type of edits")
    if any(not _valid_label(name) for group in groups.values() for name in group.values()):
        raise _invalid("expected a plain display name, 1-128 characters")
    return groups


class _BundledLoader(yaml.SafeLoader):
    """Reject duplicate explicit YAML keys before resolving bundled merge inheritance."""

    def construct_document(self, root):
        stack, seen = [root], set()
        while stack:
            node = stack.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, MappingNode):
                keys = set()
                for key, value in node.value:
                    if key.tag not in {"tag:yaml.org,2002:str", "tag:yaml.org,2002:merge"} or key.value in keys:
                        raise _invalid("invalid or duplicate bundled YAML key")
                    keys.add(key.value)
                    stack.append(value)
            elif isinstance(node, SequenceNode):
                stack.extend(node.value)
        return super().construct_document(root)


def _with_labels(raw: bytes, group: str, edits: dict[str, str]) -> bytes:
    if not isinstance(raw, bytes) or not raw or len(raw) > _MAX_BUNDLE_BYTES:
        raise _invalid("invalid bundled document size")
    try:
        source = yaml.load(raw.decode("utf-8"), Loader=_BundledLoader)
    except (UnicodeError, yaml.YAMLError, RecursionError):
        raise _invalid("invalid bundled YAML") from None
    if not isinstance(source, dict) or set(source) != {group} or not isinstance(source[group], list):
        raise _invalid("invalid bundled document")
    rows = source[group]
    if not all(isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("display_name"), str) for row in rows):
        raise _invalid("invalid bundled identities")
    known = {row["id"] for row in rows}
    if len(known) != len(rows) or edits.keys() - known:
        raise _invalid("duplicate or unknown identity")
    if all(row["display_name"] == edits.get(row["id"], row["display_name"]) for row in rows):
        return raw
    # Rebuild only the known field on matched rows; every other subtree comes solely
    # from the local baseline. Shallow copying a row also avoids mutating YAML aliases.
    rendered = [dict(row, display_name=edits[row["id"]]) if row["id"] in edits else row for row in rows]
    return yaml.safe_dump({group: rendered}, allow_unicode=True, sort_keys=False).encode("utf-8")


def apply_display_overlay(
    overlay: bytes, *, bundled_providers: bytes, bundled_models: bytes,
) -> tuple[bytes, bytes]:
    """Return the two materialized, stable-for-this-application catalog documents."""
    edits = _edits(overlay)
    return (_with_labels(bundled_providers, "providers", edits["providers"]),
            _with_labels(bundled_models, "models", edits["models"]))
