"""Public, run-linked receipts. Model prose and current action-card state are separate."""
from __future__ import annotations

import json
import re

from .assistant_runtime_contract import TERMINAL_RUN_STATUSES

SCOPE_EVENT = "business_scope_recorded"
PROPOSAL_EVENT = "business_proposal_committed"
MAX_REVISIONS_SHOWN = 32


def business_observations(conn, run_ids):
    """One lookup per bounded message page; never trusts model-reported action IDs.

    Receipts describe committed revisions during a run, not later confirmations,
    job status or physical delivery. The existing action and asset APIs provide
    those current observations; this historical receipt must not change later.
    """
    ids = tuple(dict.fromkeys(run_ids))
    if not ids:
        return {}
    result = {}
    failed_writes = set()
    rows = conn.execute(
        "SELECT e.run_id,e.event_type,e.payload_json,r.status,"
        "CASE WHEN e.event_type=? AND r.completed_at IS NOT NULL THEN EXISTS("
        "SELECT 1 FROM assistant_run_events f WHERE f.run_id=e.run_id "
        "AND f.event_type IN ('tool_finished','tool_rejected') AND json_extract(f.payload_json,'$.status')='error' "
        "AND json_extract(f.payload_json,'$.name') IN ('propose_image','propose_video','revise_media_proposal') "
        "AND f.sequence > COALESCE((SELECT MAX(c.sequence) FROM assistant_run_events c "
        "WHERE c.run_id=e.run_id AND c.event_type=?),0)) "
        "ELSE 0 END AS failed_proposal FROM assistant_run_events e JOIN assistant_runs r ON r.id=e.run_id "
        "WHERE e.run_id IN (" + ",".join("?" for _ in ids) + ") AND e.event_type IN (?,?) ORDER BY e.run_id,e.sequence",
        (SCOPE_EVENT, PROPOSAL_EVENT, *ids, SCOPE_EVENT, PROPOSAL_EVENT),
    )
    for row in rows:
        data = json.loads(row["payload_json"])
        run_id, event = row["run_id"], row["event_type"]
        if not isinstance(data, dict):
            continue
        if row["failed_proposal"] and row["status"] in TERMINAL_RUN_STATUSES:
            failed_writes.add(run_id)
        if event == SCOPE_EVENT and data.get("scope") not in {"read_or_propose", "search_only"}:
            continue
        if event == PROPOSAL_EVENT and not (
            isinstance(data.get("action_id"), str) and re.fullmatch(r"[0-9a-f]{32}", data["action_id"])
            and type(data.get("version")) is int and data["version"] > 0
        ):
            continue
        item = result.setdefault(run_id, {
            "version": 1, "answer_is_receipt": False, "scope": "read_or_propose",
            "cleanup": "not_available", "media_execution": "human_confirmation_required",
            "proposal_revision_count": 0, "proposal_revisions": [],
            "receipts_complete": False,
        })
        if event == SCOPE_EVENT:
            item["scope"] = data["scope"]
            item["receipts_complete"] = data.get("complete") is True
        else:
            item["proposal_revision_count"] += 1
            if len(item["proposal_revisions"]) < MAX_REVISIONS_SHOWN:
                item["proposal_revisions"].append({"action_id": data["action_id"], "version": data["version"]})
    for run_id, item in result.items():
        if not item.pop("receipts_complete"):
            # A run that began on the old implementation may have earlier
            # unrecorded edits. Keep the known references but no exact total.
            item["receipts_complete"] = False
            item["proposal_revision_count"] = None
        elif run_id in failed_writes:
            item["proposal_write_outcome"] = ("rejected_after_commit" if item["proposal_revision_count"] else
                                              "rejected_without_commit")
    return result


def answer_receipt(observation, output):
    if observation is not None:
        return observation
    # Pre-upgrade replies have no atomic run/revision observation. Never
    # misrepresent unknown historical evidence as zero committed proposals.
    if isinstance(output, dict) and output.get("engine") == "native_tools":
        return {"version": 0, "answer_is_receipt": False, "proposal_revision_count": None}
    return None
