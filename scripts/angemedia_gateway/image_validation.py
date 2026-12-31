"""Bounded validation of actual generated raster data, independent of database or HTTP."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from PIL import Image, UnidentifiedImageError
from .svg_output import SVG_MAX_BYTES, UnsafeSvgOutput, validate_static_svg

_IMAGE_EXTENSIONS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}
MAX_IMAGE_PIXELS = 32 * 1024 * 1024
MAX_DECODE_PIXELS = 128 * 1024 * 1024
MAX_IMAGE_FRAMES = 64


class InvalidGeneratedImage(RuntimeError):
    """Unusable or excessive provider output; do not retry generation."""


def _require_container_end(stream: BinaryIO, kind: str, size: int) -> None:
    # Pillow can tolerate truncated trailers even after verify().
    # Require the actual format terminator or complete declared RIFF length.
    if kind == "WEBP":
        stream.seek(0)
        header = stream.read(12)
        valid = len(header) == 12 and int.from_bytes(header[4:8], "little") + 8 == size
    else:
        terminal = {"PNG": bytes.fromhex("0000000049454e44ae426082"),
                    "JPEG": bytes.fromhex("ffd9"), "GIF": b";"}[kind]
        stream.seek(max(0, size-len(terminal)))
        valid = stream.read(len(terminal) + 1) == terminal
    if not valid:
        raise InvalidGeneratedImage("Generated image has an incomplete container")
    stream.seek(0)


def validate_image_stream(stream: BinaryIO, *, max_bytes: int, svg: bool = False) -> str:
    """Verify container and decode bounded frames; return extension from the actual format."""
    try:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(0)
        if not 0 < size <= max_bytes:
            raise InvalidGeneratedImage("Generated image is empty or exceeds the byte limit")
        if svg:
            validate_static_svg(stream.read(SVG_MAX_BYTES + 1))
            return ".svg"
        with Image.open(stream, formats=tuple(_IMAGE_EXTENSIONS)) as image:
            kind = image.format
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise InvalidGeneratedImage("Generated image exceeds the pixel limit")
            image.verify()
        _require_container_end(stream, kind, size)
        stream.seek(0)
        with Image.open(stream, formats=tuple(_IMAGE_EXTENSIONS)) as image:
            decoded_pixels = 0
            # Avoid unbounded n_frames scans on malicious animated containers.
            for frame in range(MAX_IMAGE_FRAMES + 1):
                try:
                    image.seek(frame)
                except EOFError:
                    break
                if frame == MAX_IMAGE_FRAMES:
                    raise InvalidGeneratedImage("Generated image exceeds the frame limit")
                pixels = image.width * image.height
                decoded_pixels += pixels
                if pixels > MAX_IMAGE_PIXELS or decoded_pixels > MAX_DECODE_PIXELS:
                    raise InvalidGeneratedImage("Generated image exceeds the decode limit")
                image.load()
        return _IMAGE_EXTENSIONS[kind]
    except InvalidGeneratedImage:
        raise
    except (OSError, ValueError, EOFError, SyntaxError, UnidentifiedImageError,
            Image.DecompressionBombError, UnsafeSvgOutput) as exc:
        raise InvalidGeneratedImage("Provider did not deliver a complete supported image") from exc
    finally:
        stream.seek(0)


def validate_image_bytes(content: bytes, *, max_bytes: int, svg: bool = False) -> str:
    with BytesIO(content) as stream:
        return validate_image_stream(stream, max_bytes=max_bytes, svg=svg)


def validate_image_file(path: Path, *, max_bytes: int, svg: bool = False) -> str:
    with path.open("rb") as stream:
        return validate_image_stream(stream, max_bytes=max_bytes, svg=svg)
