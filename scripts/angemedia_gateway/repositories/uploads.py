"""Upload repository."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import HTTPException

from .. import config as C
from ..db.connection import db_transaction
from ..helpers import safe_unlink_under
from ..storage_files import storage_parts


def save_upload(row: dict[str, Any], *, conn: sqlite3.Connection | None = None) -> None:
    if conn is None:  # Compatibility entry point for callers recording uploads only.
        with db_transaction(immediate=True) as transaction:
            save_upload(row, conn=transaction)
        return
    conn.execute(
        "INSERT INTO uploads(id,filename,original_filename,role,content_type,url,local_path,created_at) "
        "VALUES(:id,:filename,:original_filename,:role,:content_type,:url,:local_path,:created_at)",
        row,
    )


def delete_upload_media(conn: sqlite3.Connection, filename: str) -> str:
    """Remove the gallery and upload records for one server-assigned storage key."""
    try:
        parts = storage_parts(filename)
        if len(parts) != 1:
            raise ValueError("not an upload filename")
    except ValueError:
        raise HTTPException(status_code=409, detail="上传文件记录不一致，未删除") from None
    path = C.UPLOAD_DIR / filename
    rows = conn.execute("SELECT local_path FROM uploads WHERE filename=? LIMIT 2", (filename,)).fetchall()
    if len(rows) > 1 or (rows and Path(rows[0]["local_path"]).absolute() != path.absolute()):
        raise HTTPException(status_code=409, detail="上传文件归属不明确，未删除")
    asset = conn.execute("SELECT source FROM assets WHERE storage_area='upload' AND relative_path=?",
                         (filename,)).fetchone()
    if asset is not None and asset["source"] != "upload":
        raise HTTPException(status_code=409, detail="上传文件归属不明确，未删除")
    try:
        removed = safe_unlink_under(str(path), C.UPLOAD_DIR, raise_on_io_error=True)
        if not removed and path.exists():
            raise OSError("not a removable file")
    except OSError:
        raise HTTPException(status_code=500, detail="上传文件删除失败，请检查文件权限") from None
    conn.execute("DELETE FROM assets WHERE storage_area='upload' AND relative_path=?", (filename,))
    conn.execute("DELETE FROM uploads WHERE filename=?", (filename,))
    return "deleted" if removed else "already_missing"


class DeleteUploadResult(NamedTuple):
    found: bool
    file_deleted: bool
    local_path: str = ""


def delete_upload(upload_id: str) -> DeleteUploadResult:
    with db_transaction(immediate=True) as conn:
        row = conn.execute("SELECT filename, local_path FROM uploads WHERE id=?", (upload_id,)).fetchone()
        if row is None:
            return DeleteUploadResult(found=False, file_deleted=False)
        delete_upload_media(conn, row["filename"])
        return DeleteUploadResult(found=True, file_deleted=True, local_path=row["local_path"])
