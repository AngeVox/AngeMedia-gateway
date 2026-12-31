"""Shared policy for paths advertised or consumed as public generated works."""
from __future__ import annotations

from pathlib import Path

from ..storage_files import internal_generated_parts
from ..repositories.image_layers import generated_file_visible
from .image_delivery import owned_image_name, owned_image_visible
from .pollinations_video_files import pollinations_video_visible
from .video_output_owner import visible_video_output


def generated_path_readable(root: Path, parts: tuple[str, ...], *, registered_video_names=None, image_catalog_row=None) -> bool:
    # The lexical guard catches even nonexistent paths and URL-decoded variants.
    if not parts or internal_generated_parts(parts):
        return False
    path = root.joinpath(*parts)
    try:
        canonical = path.resolve(strict=True)
        actual_parts = canonical.relative_to(root).parts
    except FileNotFoundError:
        # Keep the existing ordinary/reference syntax contract; a real reader
        # still requires the file and pins every directory component.
        canonical, actual_parts = path, parts
    except (OSError, ValueError, RuntimeError):
        return False
    # Path equality is case-insensitive on Windows: it catches short names,
    # symlinks and trailing-dot aliases, but a separate comparison below is
    # necessary for the reserved ownership namespace.
    if canonical != path or internal_generated_parts(actual_parts):
        return False
    scoped = owned_image_name(parts[-1].casefold()) or owned_image_name(actual_parts[-1].casefold())
    if scoped and (len(parts) != 1 or parts != actual_parts or not owned_image_name(parts[-1])
                   or not owned_image_visible(parts[-1], catalog_row=image_catalog_row)):
        return False
    # Preserve the existing layer / video publication contracts. Check both
    # forms when a case-insensitive filesystem resolves a differently cased name.
    candidates = (path,) if parts == actual_parts else (path, canonical)
    return all(generated_file_visible(candidate, catalog_row=image_catalog_row)
               and pollinations_video_visible(candidate)
               and visible_video_output(candidate, registered_names=registered_video_names)
               for candidate in candidates)
