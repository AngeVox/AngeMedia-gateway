"""One opened output, validated before a short registration transaction. Never cached."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import stat
from typing import BinaryIO

from .. import config as C
from ..video_container import InvalidVideoContainer, validate_video_stream


class VideoFileChanged(InvalidVideoContainer):
    """The file/owner to be registered is no longer the one we checked."""


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _output_path(path):
    """Reject aliases, links and directories outside the current output root."""
    candidate = Path(path).absolute()
    root = C.OUTPUT_DIR.resolve()
    resolved = candidate.resolve(strict=True)
    if resolved != candidate or not resolved.is_relative_to(root):
        raise VideoFileChanged("Unstable video output path")
    return resolved, resolved.relative_to(root).as_posix()


@dataclass(frozen=True)
class VideoFileProof:
    path: Path
    relative_path: str
    job_id: str
    _handle: BinaryIO
    _handle_stamp: tuple
    _path_stamp: tuple

    @property
    def url_path(self):
        return "/generated/" + self.relative_path

    @property
    def size(self):
        return self._handle_stamp[3]

    def require_current(self, path, *, job_id):
        try:
            if self._handle.closed or job_id != self.job_id:
                raise VideoFileChanged("Video registration owner changed")
            resolved, relative = _output_path(path)
            if (resolved != self.path or relative != self.relative_path
                    or _identity(resolved.stat(follow_symlinks=False)) != self._path_stamp
                    or _identity(os.fstat(self._handle.fileno())) != self._handle_stamp):
                raise VideoFileChanged("Video output changed before registration")
        except (OSError, ValueError, RuntimeError) as exc:
            if isinstance(exc, VideoFileChanged):
                raise
            raise VideoFileChanged("Video output no longer accessible") from exc

    def asset_url(self, asset):
        if (asset.get("job_id") != self.job_id or asset.get("storage_area") != "output"
                or asset.get("source") != "generated" or asset.get("media_type") != "video"
                or asset.get("relative_path") != self.relative_path or asset.get("url_path") != self.url_path
                or asset.get("size") != self.size):
            return None
        self.require_current(self.path, job_id=asset["job_id"])
        return self.url_path


@contextmanager
def prepare_video_file(path, *, job_id, extension=None):
    resolved, relative = _output_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(resolved, flags), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or not info.st_ino:
            raise VideoFileChanged("Video output has no stable file identity")
        handle_stamp = _identity(info)
        path_stamp = _identity(resolved.stat(follow_symlinks=False))
        # On Windows path stat and fd stat may expose different ctime semantics.
        # Compare the common identity/content fields across the two views and
        # keep both change-time stamps for subsequent same-view comparisons.
        if handle_stamp[:-1] != path_stamp[:-1]:
            raise VideoFileChanged("Video output changed while opening")
        proof = VideoFileProof(resolved, relative, job_id, handle, handle_stamp, path_stamp)
        proof.require_current(path, job_id=job_id)
        validate_video_stream(handle, extension=extension or resolved.suffix)
        proof.require_current(path, job_id=job_id)
        yield proof
