"""视频先写入隐藏的暂存区，入库时再在本地原子更名。"""
from contextlib import closing, contextmanager
from pathlib import Path
import os
import re
from uuid import uuid4

from .. import config as C
from ..db.connection import db_connect
from ..providers.errors import ProviderProtocolError
from ..storage_files import storage_directory

_FOLDER = ".pollinations-video"
_STAGING = "staged"
_PUBLIC_NAME = re.compile(r"[a-f0-9]{32}\.mp4")


def pollinations_video_file(job_id, *, staged=False):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise ValueError("Invalid video job identity")
    root = C.OUTPUT_DIR.resolve()
    directory = root / _FOLDER / _STAGING if staged else root / _FOLDER
    directory.mkdir(parents=True, exist_ok=True)
    if directory.resolve() != directory:
        raise ValueError("Invalid video output directory")
    path = directory / f"{job_id}.mp4"
    if path.is_symlink():
        raise ValueError("Invalid video output path")
    return path


@contextmanager
def temporary_video_file(job_id):
    path = pollinations_video_file(job_id, staged=True)
    temporary = path.with_name(f"{path.stem}.{uuid4().hex}.part")
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def pollinations_video_visible(path: Path):
    parts = path.relative_to(C.OUTPUT_DIR.resolve()).parts
    if not parts or parts[0].lower() != _FOLDER:
        return True
    if len(parts) != 2 or not _PUBLIC_NAME.fullmatch(parts[1]):
        return False
    with closing(db_connect()) as conn:
        return conn.execute(
            "SELECT 1 FROM assets WHERE storage_area='output' AND relative_path=? AND provider='pollinations'",
            (path.relative_to(C.OUTPUT_DIR.resolve()).as_posix(),),
        ).fetchone() is not None


def _registered(conn, relative):
    return conn.execute("SELECT 1 FROM assets WHERE storage_area='output' AND relative_path=?",
                        (relative.as_posix(),)).fetchone() is not None


def place_unregistered_video(conn, source, path):
    """Final-name bytes remain private until registration. Never displace a prior asset."""
    relative = path.relative_to(C.OUTPUT_DIR.resolve())
    if path.exists() or _registered(conn, relative):
        raise ProviderProtocolError("Pollinations video output already exists")
    os.replace(source, path)
    return path.stat(follow_symlinks=False)


def discard_unregistered_download(conn, path: Path, original):
    """Discard only this unchanged, freshly retrieved, unpublished file."""
    relative = path.relative_to(C.OUTPUT_DIR.resolve())
    if _registered(conn, relative):
        return
    with storage_directory(C.OUTPUT_DIR.resolve(), relative.parts[:-1]) as directory:
        try:
            current = directory.stat(path.name)
        except FileNotFoundError:
            return
        if (os.path.samestat(original, current) and original.st_ino
                and (current.st_size, current.st_mtime_ns, current.st_ctime_ns)
                == (original.st_size, original.st_mtime_ns, original.st_ctime_ns)):
            directory.unlink(path.name)
