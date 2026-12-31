"""有界业务读模型；复用已有仓库与服务，公开字段不含凭据或原始载荷。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..helpers import now_iso
from ..job_time import utc_stamp
from ..repositories.assets import get_asset, list_assets
from ..repositories.job_search import search_job_page
from ..presenters.assets import controlled_asset_path
from .assistant_tools import AssistantToolNotFound
from .diagnostics_summary import DiagnosticsSummaryService


def _page(rows, args, *, filters, exact=False):
    """额外取一条判断后续页；count 仍是本页数量，不冒充全量统计。"""
    limit, offset = args["limit"], args["offset"]
    has_more = not exact and len(rows) > limit
    page = rows[:limit]
    next_offset = offset + limit
    return page, {
        "count": len(page), "limit": limit, "offset": offset,
        "scope": "local_exact_id" if exact else "local_database_page",
        "filters": filters, "sort": "created_at_desc",
        "has_more": has_more,
        "next_offset": next_offset if has_more and next_offset <= 10000 else None,
        "observed_at": now_iso(),
        "page_created_at_range": {
            "oldest": page[-1].get("created_at") if page else None,
            "newest": page[0].get("created_at") if page else None,
        },
    }


def read_jobs(args):
    filters = {key: args.get(key) for key in ("kind", "status", "provider", "model")}
    field = args.get("time_field", "created_at")
    start, end = args.get("start_at"), args.get("end_at")
    if hours := args.get("last_hours"):
        now = datetime.now(timezone.utc)
        start = (now - timedelta(hours=hours)).isoformat(timespec="microseconds")
        end = now.isoformat(timespec="microseconds")
    rows, total = search_job_page(filters, time_field=field, start_at=start, end_at=end,
                                  limit=args["limit"] + 1, offset=args["offset"])
    items, metadata = _page(rows, args, filters=filters)
    metadata["sort"] = f"{field}_desc"
    if field != "created_at":
        created = sorted((r["created_at"] for r in items if utc_stamp(r["created_at"])), key=utc_stamp)
        metadata["page_created_at_range"] = {"oldest": created[0] if created else None,
                                              "newest": created[-1] if created else None}
    window = {"field": field, "start_at": start, "end_at": end, "timezone": "UTC",
              "bounds": "[start_at,end_at)", "missing_or_invalid_excluded": bool(start or field == "completed_at")}
    return {"items": items, **metadata, "matched_total": total, "time_range": window}, (
        f"符合筛选的本地任务共 {total} 条，本页 {len(items)} 条"
    )


def read_assets(args):
    exact = bool(args.get("asset_id"))
    if exact:
        row = get_asset(args["asset_id"])
        if row is None or (args.get("job_id") and row.get("job_id") != args["job_id"]) or (
            args.get("media_type") and row.get("media_type") != args["media_type"]
        ):
            raise AssistantToolNotFound("asset not found")
        rows = [row]
    else:
        rows = list_assets(limit=args["limit"] + 1, offset=args["offset"], job_id=args.get("job_id"), media_type=args.get("media_type"))
    rows, metadata = _page(rows, args, filters={key: args.get(key) for key in ("asset_id", "job_id", "media_type")}, exact=exact)
    items = [{**{key: row.get(key) for key in ("id", "job_id", "media_type", "source", "model", "provider", "size", "duration_ms", "created_at")},
              "url_path": controlled_asset_path(row.get("url_path"))} for row in rows]
    return {"items": items, **metadata, "file_access_verified": False}, f"本页本地作品记录 {len(items)} 条；无记录不代表上游未生成或扣费"


def read_diagnostics(_args):
    data = DiagnosticsSummaryService().assistant_summary()
    return data, "已读取本地有限诊断；目录存在或 broker 可连不代表可以写盘、worker 在线或上游生成正常"


def read_queue(_args):
    return DiagnosticsSummaryService().assistant_queue_summary(), "已读取本地队列与投递状态，未验证 worker 存活或实际生成"


def bounded_result(name, args, payload):
    data, summary = payload
    if name == "recent_logs":
        data = {**data, "sources": [{**item, "lines": [line[:240] for line in item["lines"][-args["line_limit"]:]]}
                                    for item in data.get("sources", [])]}
    elif name == "channel_safe_summary":
        data = {**data, "channels": data["channels"][args["offset"]:args["offset"] + args["limit"]],
                "limit": args["limit"], "offset": args["offset"]}
    return data, summary
