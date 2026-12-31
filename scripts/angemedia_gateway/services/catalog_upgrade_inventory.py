"""Offline catalog evidence from the caller's snapshot. Never open another DB or repair it."""
from ..providers.catalog.revision import CatalogSnapshotUnavailable, LEGACY_V5_DIGEST, valid_digest
from ..providers.catalog.snapshot_store import checked_revision_in, selected_revision_in


def scan_catalog_revisions(conn, out):
    try:
        active = selected_revision_in(conn).digest
    except CatalogSnapshotUnavailable as exc:
        active = None
        out.add("catalog_selection_unavailable", True, cause=str(exc))

    # A NULL job pin refers to v5, not today's selected version. Validate each
    # distinct digest once, without materializing all job rows in Python.
    rows = conn.execute("""
        WITH revisions(digest, active, in_flight) AS (
            SELECT digest, 0, 0 FROM catalog_snapshots
            UNION ALL SELECT ?, 1, 0 WHERE ? IS NOT NULL
            UNION ALL SELECT coalesce(catalog_digest, ?), 0, max(status IN ('queued','running'))
                FROM jobs GROUP BY catalog_digest
            UNION ALL SELECT h.digest, 0, 1 FROM job_catalog_holds h
                JOIN jobs j ON j.id=h.job_id WHERE j.status IN ('queued','running')
        ) SELECT digest, max(active), max(in_flight) FROM revisions GROUP BY digest
    """, (active, active, LEGACY_V5_DIGEST))
    for digest, selected, in_flight in rows:
        try:
            checked_revision_in(conn, digest)
        except CatalogSnapshotUnavailable as exc:
            # Only fixed diagnostic codes and well-formed content digests are public.
            facts = {"cause": str(exc)}
            if valid_digest(digest):
                facts["catalog_digest"] = digest
            if selected:
                out.add("catalog_active_revision_unavailable", True, **facts)
            if in_flight:
                out.add("catalog_inflight_revision_unavailable", True, **facts)
            if not selected and not in_flight:
                out.add("catalog_history_revision_unavailable", False, **facts)
