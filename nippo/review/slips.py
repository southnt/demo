"""Deadline edits observed in the project's seven-calendar-day journal."""
from dataclasses import dataclass
from datetime import date, datetime

from nippo.review import daily
from nippo.sources import to_ict


@dataclass(frozen=True)
class Slip:
    key: str
    edits: list[dict]
    postponements: int
    net_days: int

    @property
    def flagged(self) -> bool:
        return self.postponements >= 2 or self.net_days >= 7


def history(snap: dict) -> tuple[list[Slip], bool]:
    start, end = daily.window_bounds(datetime.fromisoformat(snap["fetched_at"]), "7d")
    by_key: dict[str, list[dict]] = {}
    for event in sorted(snap.get("activity", []), key=lambda e: (to_ict(e["created"]), e["id"])):
        if not event["key"] or not start <= to_ict(event["created"]) <= end:
            continue
        for change in event["changes"]:
            if change["field"] == "limitDate":
                by_key.setdefault(event["key"], []).append(
                    {**change, "id": event["id"], "time": event["created"]}
                )
    rows = []
    for key, edits in by_key.items():
        # Sum only observed pairs. Never bridge a removal, addition or gap in the feed.
        days = sum((date.fromisoformat(e["new"]) - date.fromisoformat(e["old"])).days
                   for e in edits if e["old"] and e["new"])
        rows.append(Slip(key, edits, sum(e["kind"] == "postponed" for e in edits), days))
    rows.sort(key=lambda r: (not r.flagged, -r.postponements, -r.net_days, r.key))
    return rows, daily.covered(snap.get("activity_coverage", {}), start)
