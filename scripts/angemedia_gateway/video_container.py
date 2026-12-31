"""Validate local sample addressing, not codec quality or remote availability."""
from pathlib import Path
from typing import BinaryIO

from . import config as C
from .video_probe_io import InvalidVideoContainer, Probe, require
from .video_probe_isobmff import verify_mp4
from .video_probe_matroska import verify_matroska


def validate_video_stream(stream: BinaryIO, *, extension: str) -> None:
    """Validate this open handle, leaving its position unchanged for the caller."""
    position = stream.tell()
    try:
        probe = Probe(stream)
        require(0 < probe.end <= C.MEDIA_DOWNLOAD_MAX_BYTES)
        ext = extension.lower()
        if ext in (".mp4", ".mov"):
            verify_mp4(probe)
        elif ext in (".webm", ".mkv"):
            verify_matroska(probe, ext == ".webm")
        else:
            require(False)
        probe.charge(0)  # Include the final read in the wall-clock budget.
    finally:
        stream.seek(position)


def validate_video_file(path: Path, *, extension: str | None = None) -> None:
    with path.open("rb") as stream:
        validate_video_stream(stream, extension=extension or path.suffix)
