"""Scoped deadline and estimate totals with the contributing keys for each cell."""
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from nippo.review import rules
from nippo.review.config import ProjectCfg


@dataclass
class Workload:
    deadlines: dict[str, list[str]] = field(default_factory=dict)
    hours: Decimal = Decimal(0)
    estimated: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def by_person(issues: list[dict], cfg: ProjectCfg, filters: dict, today: date) -> dict[int | None, Workload]:
    windows = rules.due_windows(issues, cfg, filters, today)
    bucket = {key: window for window, keys in windows.items() for key in keys}
    people: dict[int | None, Workload] = {}
    for issue in issues:
        if not rules.in_scope(issue, filters):
            continue
        row = people.setdefault(issue["assignee_id"], Workload())
        key = issue["key"]
        if key in bucket:
            row.deadlines.setdefault(bucket[key], []).append(key)
        if issue["estimate"] is None:
            row.missing.append(key)
        else:
            row.hours += Decimal(str(issue["estimate"]))
            row.estimated.append(key)
    return people
