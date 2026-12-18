"""Read-only project queue, independent of action and reminder eligibility."""
from dataclasses import dataclass
from datetime import datetime

from nippo.review.daily import status_names
from nippo.sources import to_ict


@dataclass(frozen=True)
class Handoff:
    issue: dict
    entered: datetime | None


def queue(snap: dict, active: list[str], labels: dict[str, str] | None) -> dict[str, list[Handoff]]:
    end = to_ict(snap["fetched_at"])
    latest = {}
    for event in sorted(snap.get("activity", []), key=lambda e: (to_ict(e["created"]), e["id"])):
        at = to_ict(event["created"])
        if at <= end:
            for change in event["changes"]:
                if change["field"] == "status" and change["old"] != change["new"]:
                    latest[event["key"]] = (change["new"], at)

    names = status_names(snap["issues"])
    groups: dict[str, list[Handoff]] = {}
    for issue in snap["issues"]:
        status, sid = issue["status"], issue.get("status_id")
        if sid == 4 or (sid is None and status == "Closed") or status in active:
            continue
        if labels is not None and status not in labels:
            continue
        target, at = latest.get(issue["key"], (None, None))
        matches = sid == target if sid is not None else names.get(target) == status
        groups.setdefault(status, []).append(Handoff(issue, at if matches else None))
    for group in groups.values():
        group.sort(key=lambda h: (h.entered is None, h.entered, h.issue["key"]))
    return dict(sorted(groups.items()))
