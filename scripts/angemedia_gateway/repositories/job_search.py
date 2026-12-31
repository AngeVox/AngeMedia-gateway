"""Read the assistant's job page and matching total from one SQLite snapshot."""
from datetime import date

from ..db.connection import db_transaction
from ..job_time import utc_stamp
from .jobs import job_equality_filters


def search_job_page(filters, *, time_field, start_at, end_at, limit, offset):
    if time_field not in {"created_at", "completed_at"}:
        raise ValueError("Invalid job event timestamp")
    conditions, values = job_equality_filters(**filters)
    clock = f"job_utc({time_field})"
    if start_at is not None:
        # Only dates within one day of the UTC window can match a signed UTC offset.
        # Cheap raw comparisons prune the archive before decoding per-row offsets and microseconds.
        first = max(date.min.toordinal(), date.fromisoformat(start_at[:10]).toordinal() - 1)
        last = min(date.max.toordinal(), date.fromisoformat(end_at[:10]).toordinal() + 1)
        conditions.extend([f"{time_field} BETWEEN ? AND ?", f"{clock} >= ?", f"{clock} < ?"])
        values += [date.fromordinal(first).isoformat(), date.fromordinal(last).isoformat() + "Z", start_at, end_at]
    elif time_field == "completed_at":
        conditions.append(f"{clock} IS NOT NULL")
    # The ordinary unbounded creation feed keeps its existing sort.
    order = clock if start_at is not None or time_field == "completed_at" else "created_at"
    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    with db_transaction() as conn:
        conn.create_function("job_utc", 1, utc_stamp, deterministic=True)
        matched = conn.execute(f"SELECT COUNT(*) FROM jobs{where}", values).fetchone()[0]
        rows = conn.execute(
            "SELECT id,kind,status,stage,model,provider,created_at,updated_at,completed_at,error_code "
            f"FROM jobs{where} ORDER BY {order} DESC, id DESC LIMIT ? OFFSET ?",
            [*values, limit, offset],
        ).fetchall()
    return [dict(row) for row in rows], matched
