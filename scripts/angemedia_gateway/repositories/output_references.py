"""Read-only output protection; existing gallery and history references are independent."""
from __future__ import annotations

from dataclasses import dataclass
import json
import ntpath
import stat
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .. import config as C
from ..storage_files import storage_parts


def output_key(relative: str) -> str:
    # Legacy Windows/case spellings conservatively protect additional files.
    normalized = "/".join(storage_parts(relative.replace("\\", "/")))
    return unicodedata.normalize("NFC", normalized).casefold()


def _url_key(value):
    if not isinstance(value, str) or not value:
        return None
    parsed = urlsplit(value)
    path = unquote(parsed.path)
    # Treat a historical local URL under an old PUBLIC_BASE_URL as protected.
    if path.startswith("/generated/"):
        return output_key(path.removeprefix("/generated/"))
    return None


def _path_keys(value):
    if not isinstance(value, str) or not value or value.startswith("[REDACTED"):
        return set()
    path = Path(value)
    try:
        return {output_key(path.relative_to(C.OUTPUT_DIR.absolute()).as_posix())}
    except ValueError:
        pass
    # Old DBs may have moved to another machine or storage root. Keep the
    # basename conservatively rather than follow a path outside our output root.
    name = ntpath.basename(value)
    return {output_key(name)} if name else set()


def _history_keys(row):
    keys = _path_keys(row["local_path"])
    def add_url(value):
        if key := _url_key(value):
            keys.add(key)
    add_url(row["result_url"])
    # Multi-image history stores only the first local_path in the indexed columns.
    raw = json.loads(row["raw_json"] or "{}")
    if not isinstance(raw, dict):
        raise ValueError("unsupported generated history")
    add_url(raw.get("video_url"))
    add_url(raw.get("url"))
    keys.update(_path_keys(raw.get("local_path")))
    data = raw.get("data", [])
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                add_url(item.get("url"))
                keys.update(_path_keys(item.get("local_path")))
    return keys


@dataclass(frozen=True)
class OutputReferences:
    assets: frozenset[str]
    history: frozenset[str]
    uncertain: bool

    def protects(self, relative):
        key = output_key(relative)
        return self.uncertain or key in self.assets or key in self.history


def output_references(conn, *, excluding_asset_id=None):
    assets, history = set(), set()
    uncertain = False
    for row in conn.execute("SELECT id,relative_path,url_path FROM assets WHERE storage_area='output'"):
        if row["id"] == excluding_asset_id:
            continue
        try:
            assets.add(output_key(row["relative_path"]))
            if key := _url_key(row["url_path"]):
                assets.add(key)
        except (TypeError, ValueError, AttributeError):
            uncertain = True
    for row in conn.execute("SELECT local_path,result_url,raw_json FROM generations"):
        try:
            history.update(_history_keys(row))
        except (TypeError, ValueError, OSError, RecursionError):
            uncertain = True
    return OutputReferences(frozenset(assets), frozenset(history), uncertain)


def active_output_jobs(conn):
    return conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone() is not None


def ordinary_loose_filename(name):
    # Do not classify hidden staging/intermediate files as user-deletable orphans.
    return not name.startswith(".") and not name.casefold().endswith((".part", ".copying")) and name == name.rstrip(" .")


def removable_regular_entry(info):
    return (stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))
