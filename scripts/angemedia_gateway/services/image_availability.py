"""Cheap availability hints from a gallery snapshot, never authorization to serve bytes."""
from __future__ import annotations

import stat
from urllib.parse import unquote, urlsplit

from .. import config as C
from ..repositories.image_layers import prime_layer_publication
from ..storage_files import storage_directory, storage_parts
from .generated_visibility import generated_path_readable
from .image_delivery import owned_image_name, owner_prefix


def _available(relative, asset):
    try:
        if unquote(relative) != relative or "?" in relative or "#" in relative:
            return False
        parts = storage_parts(relative)
        root = C.OUTPUT_DIR.resolve()
        if not generated_path_readable(root, parts, image_catalog_row=asset):
            return False
        with storage_directory(root, parts[:-1]) as folder:
            info = folder.stat(parts[-1])
        expected = asset.get("size") if asset else None
        # Older, unscoped rows may carry the schema default 0 instead of a known size.
        size_ok = expected is None or info.st_size == expected or (expected == 0 and not owned_image_name(parts[-1]))
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        return stat.S_ISREG(info.st_mode) and not reparse and info.st_size > 0 and size_ok
    except (ValueError, OSError, RuntimeError):
        return False


def image_catalog_url(asset):
    """The rendered path must refer to this actual catalog row in the managed output area."""
    relative = asset.get("relative_path")
    if ((asset.get("storage_area"), asset.get("source"), asset.get("media_type")) != ("output", "generated", "image")
            or not isinstance(relative, str) or not relative or asset.get("url_path") != "/generated/" + relative):
        return None
    return asset["url_path"] if _available(relative, asset) else None


def collect_image_history_refs(rows, conn):
    """Collect the registered paths in one indexed lookup, not one query per history row.

    Never expose a prompt-matched or detached *other* job's output. Unregistered
    pre-catalog legacy names can be retained where the original media policy allows.
    The caller applies file checks only after releasing the read connection.
    """
    from ..media_url_policy import is_generated_local_url

    refs = []
    for row in rows:
        url = row.get("result_url")
        if row.get("media_type") != "image" or not isinstance(url, str) or not url:
            continue
        try:
            if not is_generated_local_url(url):
                continue  # Do not probe or rewrite remote-only history.
            parsed = urlsplit(url)
        except ValueError:
            continue
        relative = parsed.path.removeprefix("/generated/")
        refs.append((row, relative if not parsed.query and not parsed.fragment else ""))
    names = {name for _, name in refs if name}
    assets = {}
    if names:
        marks = ",".join("?" for _ in names)
        assets = {r["relative_path"]: dict(r) for r in conn.execute(
            "SELECT storage_area, relative_path, source, media_type, job_id, size, url_path FROM assets "
            "WHERE storage_area='output' AND media_type='image' AND source='generated' "
            f"AND relative_path IN ({marks})", tuple(names))}
    prime_layer_publication(assets.values(), conn=conn)
    return [(row, name, assets.get(name)) for row, name in refs]


def apply_image_history_availability(refs):
    for row, name, asset in refs:
        job = row.get("job_id")
        if asset:
            visible = (not job or not asset["job_id"] or asset["job_id"] == job)
            if visible and job and owned_image_name(name):
                visible = name.startswith(owner_prefix(job))
            visible = visible and image_catalog_url(asset)
        else:
            visible = name and not owned_image_name(name.casefold()) and _available(name, None)
        if not visible:
            row["result_url"] = ""
            row["delivery_status"] = "unavailable"
