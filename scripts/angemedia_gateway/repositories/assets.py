"""Assets 相关 DB helper。"""
from __future__ import annotations

import ntpath
import sqlite3
import unicodedata
from contextlib import closing
from typing import Any

from fastapi import HTTPException

from .. import config as C
from ..db.connection import db_connect, db_transaction
from ..helpers import now_iso, safe_unlink_under
from ..job_sanitizer import sanitize_error_text
from ..layer_paths import is_layer_relative_path
from .uploads import delete_upload_media
from .output_references import active_output_jobs, output_references


def save_asset(
    *,
    id: str,
    filename: str,
    storage_area: str,
    relative_path: str,
    url_path: str,
    media_type: str,
    source: str,
    size: int = 0,
    prompt: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    duration_ms: int | None = None,
    job_id: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> None:
    """写入资产记录，(storage_area, relative_path) 冲突时更新 metadata，保留 created_at。

    job_id 冲突处理：
    - 新 job_id 为 None → 不覆盖已有 job_id
    - 图片可为旧记录补写 job_id；视频路径冲突仅允许已知的同一任务更新
    - 已有 job_id 非空 → 不覆盖已有 job_id
    """
    now = now_iso()
    def write(connection: sqlite3.Connection) -> None:
        written = connection.execute(
                """
                INSERT INTO assets(
                    id, filename, storage_area, relative_path, url_path,
                    media_type, source, size, prompt, model, provider,
                    duration_ms, created_at, job_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(storage_area, relative_path) DO UPDATE SET
                    filename=excluded.filename,
                    url_path=excluded.url_path,
                    media_type=excluded.media_type,
                    source=excluded.source,
                    size=excluded.size,
                    prompt=excluded.prompt,
                    model=excluded.model,
                    provider=excluded.provider,
                    duration_ms=excluded.duration_ms,
                    job_id=CASE WHEN assets.job_id IS NULL AND excluded.job_id IS NOT NULL THEN excluded.job_id ELSE assets.job_id END
                WHERE (assets.media_type != 'video' AND excluded.media_type != 'video'
                       AND (excluded.relative_path NOT GLOB 'image-job-*' OR assets.job_id IS excluded.job_id))
                      OR assets.job_id IS excluded.job_id
                """,
                (
                    id, filename, storage_area, relative_path, url_path,
                    media_type, source, size, sanitize_error_text(prompt, limit=8000),
                    sanitize_error_text(model, limit=256), sanitize_error_text(provider, limit=256),
                    duration_ms, now, job_id,
                ),
        )

        if not written.rowcount:
            raise ValueError("Generated asset belongs to another job")

    try:
        if conn is not None:
            write(conn)
        else:
            with closing(db_connect()) as connection:
                write(connection)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=400, detail="资产记录写入失败") from exc


# Storage keys remain the identity. A historical upload record supplies only a
# display label; missing or ambiguous metadata must not hide or multiply an asset.
_ASSET_CATALOG = """FROM (
    SELECT a.*, CASE WHEN a.storage_area='upload' AND a.source='upload' THEN (
        SELECT upload_label(MIN(u.original_filename)) FROM uploads AS u
        WHERE u.filename=a.relative_path HAVING COUNT(*)=1
    ) END AS display_name FROM assets AS a
)"""


def _upload_label(value: str | None) -> str | None:
    if not isinstance(value, str) or "://" in value:
        return None
    # Some old clients sent a full Windows or Unix path. Filter and return only
    # its final component, never use the label to resolve a file or build a URL.
    name = ntpath.basename(value)
    name = "".join(c for c in name if unicodedata.category(c) not in {"Cc", "Cf"}).strip()
    return sanitize_error_text(name, limit=255) if name and name not in {".", ".."} else None


def _read_catalog(conn, projection, suffix="", params=()):
    conn.create_function("upload_label", 1, _upload_label, deterministic=True)
    # SQLite lower() folds ASCII only; a copied non-ASCII title must still be findable.
    conn.create_function("asset_label_fold", 1, lambda s: s.casefold() if s else s, deterministic=True)
    return conn.execute(f"SELECT {projection} {_ASSET_CATALOG}{suffix}", params).fetchall()


def get_asset(asset_id: str) -> dict[str, Any] | None:
    """按 ID 查询单条资产，不存在时返回 None。"""
    with closing(db_connect()) as conn:
        rows = _read_catalog(conn, "*", " WHERE id = ?", (asset_id,))
    return dict(rows[0]) if rows else None


def _asset_where(*, media_type=None, source=None, job_id=None, query=None):
    """列表、计数和统计共用参数化条件；空字符串不暗中放宽成全库。"""
    if media_type is not None and media_type not in {'image', 'video'}:
        raise ValueError('媒体类型无效')
    if source is not None and source not in {'generated', 'upload'}:
        raise ValueError('作品来源无效')
    clauses, params = [], []
    for name, value in (('media_type', media_type), ('source', source), ('job_id', job_id)):
        if value is not None:
            clauses.append(name + ' = ?')
            params.append(value)
    if query and query.strip():
        # Literal substring search: wildcard characters in a pasted filename remain literal.
        term = query.strip().lower()
        clauses.append("(instr(lower(filename), ?) OR instr(lower(id), ?) OR instr(lower(substr(prompt,1,600)), ?) "
                       "OR instr(asset_label_fold(display_name), ?))")
        params.extend((term, term, term, query.strip().casefold()))
    return (' WHERE ' + ' AND '.join(clauses) if clauses else ''), params


def list_assets(limit: int = 100, offset: int = 0, job_id: str | None = None,
                *, media_type: str | None = None, source: str | None = None, query: str | None = None,
                conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    """按稳定的时间和编号顺序分页；保留原默认参数及事务内读取能力。"""
    limit = max(1, min(limit, 500))
    offset = max(0, offset)
    where, params = _asset_where(media_type=media_type, source=source, job_id=job_id, query=query)
    suffix = where + " ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    if conn is not None:
        rows = _read_catalog(conn, "*", suffix, params)
    else:
        with closing(db_connect()) as connection:
            rows = _read_catalog(connection, "*", suffix, params)
    return [dict(row) for row in rows]


def count_assets(*, media_type: str | None = None, source: str | None = None, job_id: str | None = None,
                 query: str | None = None) -> int:
    """原统计入口沿用同一过滤条件，避免列表和计数解释不同。"""
    where, params = _asset_where(media_type=media_type, source=source, job_id=job_id, query=query)
    with closing(db_connect()) as conn:
        row, = _read_catalog(conn, "COUNT(*) AS total", where, params)
    return int(row["total"])


def summarize_assets(*, conn: sqlite3.Connection, media_type=None, source=None, job_id=None, query=None) -> dict[str, int]:
    """在调用方的同一快照聚合完整匹配范围，不依赖当前页样本。"""
    where, params = _asset_where(media_type=media_type, source=source, job_id=job_id, query=query)
    row, = _read_catalog(
        conn, "COUNT(*) AS total, COALESCE(SUM(media_type='image'),0) AS image, "
        "COALESCE(SUM(media_type='video'),0) AS video, COALESCE(SUM(size),0) AS size_bytes",
        where, params,
    )
    return {key: int(row[key]) for key in ('total', 'image', 'video', 'size_bytes')}


def delete_asset(asset_id: str) -> bool:
    """Compatibility wrapper for callers that only need to know whether a record was removed."""
    return delete_asset_with_result(asset_id) is not None


def delete_asset_with_result(asset_id: str) -> str | None:
    """One asset's removal. Never discard a file still referenced by other records."""
    file_status = None
    try:
        with db_transaction(immediate=True) as conn:
            row = conn.execute("SELECT storage_area,relative_path,job_id FROM assets WHERE id=?", (asset_id,)).fetchone()
            if row is None:
                return None
            relative_path = str(row["relative_path"])
            if row["storage_area"] == "upload":
                file_status = delete_upload_media(conn, relative_path)
                return file_status
            if is_layer_relative_path(relative_path):
                raise HTTPException(status_code=409, detail={"code": "layer_group_requires_group_deletion"})
            if row["job_id"] and conn.execute("SELECT 1 FROM jobs WHERE id=? AND status IN ('queued','running')",
                                              (row["job_id"],)).fetchone():
                raise HTTPException(status_code=409, detail={"code": "asset_generation_in_progress"})
            references = output_references(conn, excluding_asset_id=asset_id)
            if references.protects(relative_path):
                file_status = "retained_referenced"
            elif active_output_jobs(conn):
                file_status = "retained_generation_in_progress"
            else:
                path = C.OUTPUT_DIR / relative_path
                try:
                    removed = safe_unlink_under(str(path), C.OUTPUT_DIR, raise_on_io_error=True)
                    if not removed:
                        # False also means non-regular/unsafe, not necessarily absent.
                        try:
                            path.lstat()
                        except FileNotFoundError:
                            pass
                        else:
                            raise OSError("not a removable file")
                except OSError:
                    raise HTTPException(status_code=500, detail={"code":"asset_file_delete_failed"}) from None
                file_status = "deleted" if removed else "already_missing"
            conn.execute("DELETE FROM assets WHERE id=?", (asset_id,))
        return file_status
    except sqlite3.DatabaseError:
        raise HTTPException(status_code=500, detail={"code": "asset_metadata_update_failed",
                            "file_status": file_status or "unknown"}) from None
