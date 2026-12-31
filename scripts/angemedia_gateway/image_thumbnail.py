"""Bounded, read-only preview derivatives. Originals remain the only reference inputs."""
from io import BytesIO
import hashlib
import os
from pathlib import Path
from threading import BoundedSemaphore

from PIL import Image, ImageOps
from .storage_files import storage_directory
from . import config as C
from .services.image_delivery import owned_image_name

THUMB_MAX_BYTES = 20 * 1024 * 1024
THUMB_MAX_PIXELS = 24_000_000
THUMB_EDGE = 480
_RASTER_TYPES = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
                 ".gif": "GIF", ".avif": "AVIF"}
_decoders = BoundedSemaphore(2)


class ThumbnailUnavailable(Exception):
    pass


def raster_thumbnail(root: Path, parts: tuple[str, ...]) -> bytes:
    expected = _RASTER_TYPES.get(Path(parts[-1]).suffix.lower())
    if not expected:
        raise ThumbnailUnavailable()
    try:
        with _decoders, storage_directory(root, parts[:-1]) as folder, folder.read(parts[-1]) as stream:
            if os.fstat(stream.fileno()).st_size > THUMB_MAX_BYTES:
                raise ThumbnailUnavailable()
            content = stream.read(THUMB_MAX_BYTES + 1)
            if len(content) > THUMB_MAX_BYTES:
                raise ThumbnailUnavailable()
            # The generated route has already verified gallery ownership. Check
            # the exact snapshot the decoder will use against the scoped name
            # (not a separate read); upload and legacy preview behavior is unchanged.
            name = parts[-1]
            if root == C.OUTPUT_DIR.resolve() and owned_image_name(name.casefold()):
                expected_digest = name.rsplit("-", 1)[-1].split(".", 1)[0]
                if not owned_image_name(name) or hashlib.sha256(content).hexdigest() != expected_digest:
                    raise ThumbnailUnavailable()
            # Decode the same bounded byte snapshot; no frames after frame 0.
            with Image.open(BytesIO(content), formats=[expected]) as im:
                if im.format != expected or im.width * im.height > THUMB_MAX_PIXELS:
                    raise ThumbnailUnavailable()
                im.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.Resampling.LANCZOS)
                oriented = ImageOps.exif_transpose(im).convert("RGBA")
                result = Image.new("RGB", oriented.size, "#e6e8ec")
                result.paste(oriented, mask=oriented.getchannel("A"))
                out = BytesIO()
                result.save(out, format="JPEG", quality=82, optimize=False)
                return out.getvalue()
    except (OSError, ValueError, TypeError, OverflowError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ThumbnailUnavailable() from exc
