"""Generated media asset persistence helpers."""
from __future__ import annotations

import uuid
import sqlite3
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .video_file_proof import VideoFileProof
from .image_delivery import ImageFileProof
from ..image_validation import InvalidGeneratedImage, validate_image_file
from .. import config as C
from ..video_container import validate_video_file, InvalidVideoContainer
from ..job_sanitizer import sanitized_json
from ..repositories.assets import save_asset


def generated_local_paths(result: dict[str, Any], media_type: str) -> list[str]:
    if media_type == "video":
        local_path = str(result.get("local_path") or "")
        return [local_path] if local_path else []
    data = result.get("data")
    if not isinstance(data, list):
        return []
    paths: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        local_path = str(item.get("local_path") or "")
        if local_path:
            paths.append(local_path)
    return paths


def generated_output_file(local_path: str) -> Path | None:
    if not local_path:
        return None
    path = Path(local_path)
    if path.is_symlink() or not path.exists() or not path.is_file():
        return None
    try:
        resolved = path.resolve()
        resolved.relative_to(C.OUTPUT_DIR.resolve())
    except (OSError, ValueError):
        return None
    return resolved


def generated_asset_url(asset: dict[str, Any]) -> str | None:
    """作品记录和真实输出文件都存在时才公开本地链接。"""
    if asset.get("media_type") == "image":
        from .image_availability import image_catalog_url
        return image_catalog_url(asset)
    url = str(asset.get('url_path') or '')
    if not url.startswith('/generated/') or '?' in url or '#' in url:
        return None
    from .generated_visibility import generated_path_readable
    from ..storage_files import storage_parts
    try:
        relative = url[len('/generated/'):]
        if not generated_path_readable(C.OUTPUT_DIR.resolve(), storage_parts(relative)):
            return None
    except ValueError:
        return None
    path = generated_output_file(str(C.OUTPUT_DIR / relative))
    if path and (asset.get("media_type") == "video" or path.suffix.lower() in {".mp4", ".mov", ".webm", ".mkv"}):
        try:
            validate_video_file(path)
        except (OSError, InvalidVideoContainer):
            return None
    return url if path else None


def generated_output_files(result: dict[str, Any], media_type: str) -> list[Path]:
    files: list[Path] = []
    for local_path in generated_local_paths(result, media_type):
        path = generated_output_file(local_path)
        if path is not None:
            files.append(path)
    return files


def save_generated_asset(
    *,
    media_type: str,
    result: dict[str, Any],
    prompt: str,
    model: str | None,
    provider: str | None,
    duration_ms: int,
    job_id: str | None = None,
    save_asset_func: Callable[..., None] = save_asset,
    conn: sqlite3.Connection | None = None,
    video_proof: VideoFileProof | None = None,
    image_proof: ImageFileProof | None = None,
) -> int:
    if media_type == "video" and conn is not None and video_proof is None:
        raise ValueError("Transactional video registration requires a prepared file")
    if video_proof is not None:
        video_proof.require_current(result.get("local_path") or "", job_id=job_id)
        files = (video_proof.path,)
    elif image_proof is not None:
        paths = generated_local_paths(result, "image")
        if media_type != "image" or len(paths) != 1:
            raise InvalidGeneratedImage("Image registration proof does not match the result")
        image_proof.require_current(paths[0], job_id=job_id)
        files = (image_proof.path,)
    else:
        files = generated_output_files(result, media_type)
        if media_type == "image" and files and conn is not None:
            raise InvalidGeneratedImage("Transactional image registration requires a prepared file")
    saved = 0
    for path in files:
        if media_type == "video" and video_proof is None:
            validate_video_file(path)
        if media_type == "image" and image_proof is None:
            validate_image_file(path, max_bytes=C.MEDIA_DOWNLOAD_MAX_BYTES, svg=path.suffix.lower()==".svg")
        filename = path.name
        proof = video_proof or image_proof
        relative_path = proof.relative_path if proof is not None else path.relative_to(C.OUTPUT_DIR.resolve()).as_posix()
        kwargs = dict(
            id=uuid.uuid4().hex,
            filename=filename,
            storage_area="output",
            relative_path=relative_path,
            url_path=f"/generated/{relative_path}",
            media_type=media_type,
            source="generated",
            size=proof.size if proof is not None else path.stat().st_size,
            prompt=prompt,
            model=model,
            provider=provider,
            duration_ms=duration_ms,
            job_id=job_id,
        )
        if conn is not None:
            kwargs["conn"] = conn
        save_asset_func(**kwargs)
        saved += 1
    return saved


def safe_output_json(result: dict[str, Any]) -> str:
    """Build a small output_json summary without storing full b64 content."""

    data = result.get("data")
    has_url = False
    has_b64 = False
    image_count = 0
    if isinstance(data, list):
        image_count = len(data)
        for item in data:
            if isinstance(item, dict):
                if item.get("url"):
                    has_url = True
                if item.get("b64_json"):
                    has_b64 = True
    summary: dict[str, Any] = {
        "provider": result.get("provider", ""),
        "model": result.get("model", ""),
        "history_id": result.get("history_id", ""),
        "image_count": image_count,
        "has_url": has_url,
        "has_b64_json": has_b64,
    }
    if result.get("output_format") in ("gif", "svg"):
        summary["output_format"] = result["output_format"]
    if result.get("output_format") == "gif":
        for key in ("frame_count", "animation_duration_ms"):
            summary[key] = result.get(key)
    if has_url:
        first = data[0] if isinstance(data, list) and data else {}
        if isinstance(first, dict) and first.get("url"):
            parsed = urlparse(str(first["url"]))
            if not parsed.query and not parsed.fragment and parsed.path.startswith("/generated/"):
                summary["url"] = parsed.path
    return sanitized_json(summary)
