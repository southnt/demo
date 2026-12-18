"""Outstanding work only. Use the first milestone as returned on each issue."""
from nippo.sources import to_ict

LABELS = ("Chưa đóng", "Trễ hạn", "Sau milestone", "Thiếu hạn", "Thiếu estimate", "Chưa giao", "Chờ bàn giao")


def readiness(snap: dict, waiting: set[str]) -> dict:
    today = to_ict(snap["fetched_at"]).date().isoformat()
    groups = {}
    for it in snap["issues"]:
        groups.setdefault(it.get("milestone") or "", []).append(it)
    result = {}
    for name in sorted(groups, key=lambda n: (not n, n.casefold())):
        issues = groups[name]
        dates = {i["milestone_due"] for i in issues if i.get("milestone_due")}
        release = dates.pop() if name and len(dates) == 1 else ""
        cells = {label: [] for label in LABELS}
        for it in issues:
            due = it.get("due")
            checks = (True, due and due < today, release and due and due > release, not due,
                      it.get("estimate") is None, it.get("assignee_id") is None, it["key"] in waiting)
            for label, match in zip(LABELS, checks, strict=True):
                if match:
                    cells[label].append(it["key"])
        result[name] = release, cells
    return result
