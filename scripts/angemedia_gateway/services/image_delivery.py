"""Owned image publication and registration proof; no database writer during full validation."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
from typing import BinaryIO
from uuid import uuid4

from .. import config as C
from ..image_validation import InvalidGeneratedImage, validate_image_stream
from ..media_response import IMAGE_B64_MAX_BYTES, decode_image_b64, decode_svg_b64
from ..storage_files import internal_generated_parts, storage_directory, storage_parts

_scope: ContextVar[str | None] = ContextVar("image_storage_owner", default=None)
_OWNED = re.compile(r"image-job-[a-f0-9]{32}-[a-f0-9]{64}\.(?:png|jpg|webp|gif|svg)")


@contextmanager
def image_storage_scope(job_id: str):
    token = _scope.set(job_id)
    try:
        yield
    finally:
        _scope.reset(token)


def owned_image_name(filename: str) -> bool:
    return bool(_OWNED.fullmatch(filename))


def owner_prefix(job_id: str):
    return "image-job-" + hashlib.sha256(job_id.encode()).hexdigest()[:32] + "-"


def stream_digest(stream: BinaryIO):
    stream.seek(0)
    digest = hashlib.sha256()
    total = 0
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        total += len(block)
        if total > C.MEDIA_DOWNLOAD_MAX_BYTES:
            raise InvalidGeneratedImage("Generated image exceeds the byte limit")
        digest.update(block)
    stream.seek(0)
    return digest.hexdigest()


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def temp_path():
    root = C.OUTPUT_DIR.resolve()
    folder = root / ".tmp"
    if folder.is_symlink():
        raise InvalidGeneratedImage("Unsafe image temporary directory")
    folder.mkdir(parents=True, exist_ok=True)
    return folder / ("image_" + uuid4().hex + ".part")


def publish_image(path: Path, *, svg: bool = False, job_id: str | None = None) -> Path:
    """The caller owns this temporary path. Verify before atomically making it public.

    If no explicit job exists (internal/legacy helper), isolate each invocation by
    a new owner rather than treating a URL or equal bytes as business identity.
    """
    owner = job_id or _scope.get() or uuid4().hex
    root = C.OUTPUT_DIR.resolve()
    with path.open("rb") as stream:
        extension = validate_image_stream(stream, max_bytes=C.MEDIA_DOWNLOAD_MAX_BYTES, svg=svg)
        digest = stream_digest(stream)
    final = root / (owner_prefix(owner) + digest + extension)
    if final.is_symlink():
        raise InvalidGeneratedImage("Unsafe image output path")
    if final.exists():
        # Same owner and bytes may be retried. Never discard a fresh file merely
        # because an earlier invocation named the same URL. Repair stale bytes.
        try:
            with final.open("rb") as current:
                if os.fstat(current.fileno()).st_size == path.stat().st_size and stream_digest(current) == digest:
                    path.unlink()
                    return final
        except OSError:
            pass
    os.replace(path, final)
    return final


@dataclass(frozen=True)
class ImageFileProof:
    path: Path
    relative_path: str
    job_id: str
    digest: str
    _handle: BinaryIO
    _handle_stamp: tuple
    _path_stamp: tuple

    @property
    def size(self):
        return self._handle_stamp[3]

    def require_current(self, path, *, job_id):
        try:
            if (self._handle.closed or job_id != self.job_id or Path(path).absolute() != self.path
                    or self.path.resolve(strict=True) != self.path
                    or stamp(self.path.stat(follow_symlinks=False)) != self._path_stamp
                    or stamp(os.fstat(self._handle.fileno())) != self._handle_stamp):
                raise InvalidGeneratedImage("Image output or owner changed before registration")
        except (OSError, ValueError) as exc:
            raise InvalidGeneratedImage("Image output no longer accessible") from exc


def _result_item(result):
    data = result.get("data")
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise InvalidGeneratedImage("Expected exactly one generated image")
    return data[0]


@contextmanager
def prepare_image_delivery(result, *, job_id: str, require_local: bool):
    """Pin validated delivery for the owning job until the short finalization transaction exits.

    A legitimate b64 response can omit the local asset. Every URL response must
    name a verified local output. Legacy/test internal executors may return a
    controlled local file; copy it to this job's namespace before registration.
    """
    item = _result_item(result)
    if not require_local:
        content = item.get("b64_json")
        if not content:
            raise InvalidGeneratedImage("Base64 response has no image")
        if result.get("output_format") == "svg":
            decode_svg_b64(content)
        else:
            decode_image_b64(content)
        # A base64 API response does not register a filesystem artifact.
        item.pop("local_path", None)
        yield None
        return
    path_value = item.get("local_path")
    if not isinstance(path_value, str) or not path_value:
        raise InvalidGeneratedImage("Generated image has no local output")
    root = C.OUTPUT_DIR.resolve()
    path = Path(path_value).absolute()
    prepared = False
    try:
        relative = path.relative_to(root).as_posix()
        parts = storage_parts(relative)
        canonical = path.resolve(strict=True)
        actual_parts = canonical.relative_to(root).parts
        scoped = owned_image_name(parts[-1].casefold()) or owned_image_name(actual_parts[-1].casefold())
        if (internal_generated_parts(parts) or internal_generated_parts(actual_parts) or canonical != path
                or (scoped and (parts != actual_parts or not owned_image_name(parts[-1])))):
            raise InvalidGeneratedImage("Unsafe generated image output path")
        with storage_directory(root, parts[:-1]) as folder, folder.read(parts[-1]) as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or not info.st_ino:
                raise InvalidGeneratedImage("Generated image has no stable identity")
            if info.st_size > C.MEDIA_DOWNLOAD_MAX_BYTES:
                raise InvalidGeneratedImage("Generated image exceeds the byte limit")
            legacy_owned = False
            if not owned_image_name(path.name) and len(parts) == 1:
                from contextlib import closing
                from ..db.connection import db_connect
                with closing(db_connect()) as conn:
                    old = conn.execute("SELECT job_id FROM assets WHERE storage_area='output' AND relative_path=? "
                                       "AND media_type='image' AND source='generated'", (path.name,)).fetchone()
                legacy_owned = bool(old and old["job_id"] == job_id)
            if not legacy_owned and (not path.name.startswith(owner_prefix(job_id)) or not owned_image_name(path.name)):
                # A provider pointing at a previous job's controlled output is
                # not evidence that it produced a new image.
                if owned_image_name(path.name):
                    raise InvalidGeneratedImage("Output belongs to a different image job")
                # Legacy/internal executor: take an independent copy.
                temporary = temp_path()
                try:
                    with temporary.open("xb") as output:
                        total = 0
                        for block in iter(lambda: handle.read(1024 * 1024), b""):
                            total += len(block)
                            if total > C.MEDIA_DOWNLOAD_MAX_BYTES:
                                raise InvalidGeneratedImage("Generated image exceeds the byte limit")
                            output.write(block)
                    path = publish_image(temporary, job_id=job_id, svg=path.suffix.lower()==".svg")
                finally:
                    temporary.unlink(missing_ok=True)
        with storage_directory(root) as folder, folder.read(path.name) as handle:
            observed = stamp(os.fstat(handle.fileno()))
            path_stamp = stamp(path.stat(follow_symlinks=False))
            if observed[:-1] != path_stamp[:-1]:
                raise InvalidGeneratedImage("Generated image changed while opening")
            extension = validate_image_stream(handle, max_bytes=C.MEDIA_DOWNLOAD_MAX_BYTES, svg=path.suffix.lower()==".svg")
            digest = stream_digest(handle)
            if not legacy_owned and path.name != owner_prefix(job_id) + digest + extension:
                raise InvalidGeneratedImage("Generated image content identity changed")
            proof = ImageFileProof(path, path.name, job_id, digest, handle, observed, path_stamp)
            proof.require_current(path, job_id=job_id)
            item.update(url=C.PUBLIC_BASE_URL + "/generated/" + path.name, local_path=str(path), localized=True)
            prepared = True
            yield proof
    except (ValueError, OSError) as exc:
        if prepared:
            raise
        raise InvalidGeneratedImage("Generated image cannot be registered") from exc



def owned_image_visible(filename: str, *, catalog_row=None) -> bool:
    if not owned_image_name(filename):
        return not owned_image_name(filename.casefold())
    if catalog_row is not None:
        # The gallery already read the persisted asset row. Never accept an unrelated
        # row as evidence; media readers without a snapshot use the database below.
        if (catalog_row.get("storage_area"), catalog_row.get("relative_path"), catalog_row.get("media_type"),
            catalog_row.get("source")) != ("output", filename, "image", "generated"):
            return False
        row = catalog_row
    else:
        from ..db.connection import db_connect
        from contextlib import closing
        with closing(db_connect()) as conn:
            row = conn.execute(
                "SELECT job_id FROM assets WHERE storage_area='output' AND relative_path=? "
                "AND media_type='image' AND source='generated'", (filename,)).fetchone()
    # Maintenance detaches completed jobs from retained gallery rows; the
    # artifact remains readable but cannot be reassigned to a later task.
    return bool(row and (row["job_id"] is None or filename.startswith(owner_prefix(row["job_id"]))))



def verify_owned_image_stream(stream: BinaryIO, filename: str):
    """Read-back guard: validate stored content identity without image decoding."""
    if not owned_image_name(filename):
        if owned_image_name(filename.casefold()):
            raise InvalidGeneratedImage("Non-canonical generated image name")
        return
    before = stamp(os.fstat(stream.fileno()))
    if not 0 < before[3] <= C.MEDIA_DOWNLOAD_MAX_BYTES:
        raise InvalidGeneratedImage("Stored image size is invalid")
    expected = filename.rsplit("-", 1)[-1].split(".", 1)[0]
    if stream_digest(stream) != expected or stamp(os.fstat(stream.fileno())) != before:
        raise InvalidGeneratedImage("Stored image content identity changed")
