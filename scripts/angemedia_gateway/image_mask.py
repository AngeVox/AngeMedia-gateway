"""Validate the documented native OpenAI image mask contract before generation."""
from __future__ import annotations

from io import BytesIO

from PIL import Image


_MAX_PIXELS = 16_777_216  # Same resource ceiling as markup inspection.
_MESSAGES = {
    "source_unreadable": "Choose a readable, still PNG, JPEG or WebP original for the mask.",
    "mask_unreadable": "The mask must be a readable, still PNG image.",
    "alpha_required": "The mask PNG must include an alpha channel for the edit area.",
    "size_mismatch": "The mask and first reference image must have identical dimensions.",
    "size_limit": "The original and mask can each contain at most 16,777,216 pixels.",
}


class ImageMaskError(ValueError):
    def __init__(self, reason: str) -> None:
        self.code = f"image_mask_{reason}"
        super().__init__(_MESSAGES[reason])


def native_openai_mask_supported(provider: str, provider_model: str) -> bool:
    """Do not infer native OpenAI rules for user-defined compatible endpoints."""
    if provider != "openai_image":
        return False
    from .providers.catalog.snapshot import get_catalog

    for model in get_catalog().models:
        if model.provider != provider or model.provider_model != provider_model:
            continue
        operation = model.operations.get("image_edit")
        return bool(operation and operation.supported and any("mask" in ref.roles for ref in operation.refs))
    return False


def _inspect(content: bytes, *, mask: bool) -> tuple[int, int]:
    reason = "mask_unreadable" if mask else "source_unreadable"
    formats = ("PNG",) if mask else ("PNG", "JPEG", "WEBP")
    try:
        with Image.open(BytesIO(content), formats=formats) as image:
            if image.width * image.height > _MAX_PIXELS:
                raise ImageMaskError("size_limit")
            if getattr(image, "is_animated", False) or image.get_format_mimetype() == "image/apng":
                raise ImageMaskError(reason)
            if mask and not image.has_transparency_data:
                raise ImageMaskError("alpha_required")
            size = image.size
            # Decode only after enforcing the existing inspection pixel budget.
            image.load()
            return size
    except ImageMaskError:
        raise
    except Image.DecompressionBombError as exc:
        raise ImageMaskError("size_limit") from exc
    except (OSError, ValueError, SyntaxError, TypeError, OverflowError) as exc:
        raise ImageMaskError(reason) from exc


def validate_openai_image_mask(source: bytes, mask: bytes) -> None:
    if _inspect(source, mask=False) != _inspect(mask, mask=True):
        raise ImageMaskError("size_mismatch")
