"""UTC instants shared by the job search contract and persisted timestamp reader."""
from datetime import datetime, timezone
import re

# Explicit offset and microsecond precision; never infer the server's local time zone.
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")


def utc_stamp(value: str | None) -> str | None:
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (OverflowError, ValueError):
        return None


def job_elapsed_seconds(started_at: str, *, now: datetime | None = None) -> float:
    """Use the persisted first claim across workers; legacy timestamps without offset are UTC."""
    start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    return max(0.0, ((now or datetime.now(timezone.utc)) - start).total_seconds())
