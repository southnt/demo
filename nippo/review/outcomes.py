"""Compare confirmed deliveries with a snapshot, without projecting reminder eligibility."""
import json
from datetime import datetime

from nippo.review import daily, rules
from nippo.review.delta import GONE
from nippo.review.graph import digest, thread
from nippo.sources import ICT, to_ict

CHANGED = "Ticket thay đổi sau khi nhắc"
UNCHANGED = "Chưa thấy thay đổi"
UNKNOWN = "Chưa xác định"
LABELS = {"status": "Trạng thái", "assignee_id": "Người phụ trách", "start": "Bắt đầu",
          "due": "Hạn", "estimate": "Estimate"}


def classify(row: dict, rec: dict, issue: dict | None, complete: bool, covered: bool, events: list) -> tuple:
    if not issue:
        return (GONE, "", None) if complete else (UNKNOWN, "Danh sách chưa đầy đủ", None)
    if not rec or not LABELS.keys() <= (rec.get("facts") or {}).keys():
        return UNKNOWN, "Thiếu dữ liệu lúc duyệt", None
    changes = []
    for field, now in rules.facts(issue).items():
        old = rec["facts"][field]
        if old != now:
            if field == "assignee_id":
                old, now = (f'{i.get("assignee", "")} (#{pid})' if pid is not None else "Chưa giao"
                            for i, pid in ((rec, old), (issue, now)))
            changes.append(f'{LABELS[field]} {old if old not in ("", None) else "—"} → '
                           f'{now if now not in ("", None) else "—"}')
    try:
        receipt = json.loads(row["receipt"] or "{}").get("id")
    except (ValueError, AttributeError):
        receipt = None
    event = next((e for e in events if to_ict(e["created"]).timestamp() > row["at"]
                  and not (receipt and e.get("comment_id") == receipt)), None)
    if event:
        changes.append(f'{daily.LABELS[event["kind"]]} {to_ict(event["created"]):%d/%m %H:%M:%S} ICT')
    if not covered:
        return UNKNOWN, "Nhật ký chưa đủ · " + (" · ".join(changes) or "Thiếu bằng chứng"), event
    return (CHANGED if changes else UNCHANGED), " · ".join(changes), event


def history(site, snap: dict, complete: bool) -> list[dict]:
    start, end = daily.window_bounds(to_ict(snap["fetched_at"]), "7d")
    issues = {it["key"]: it for it in snap["issues"]}
    by_key = {}
    for event in sorted(snap.get("activity", []), key=lambda e: e["created"], reverse=True):
        if start <= to_ict(event["created"]) <= end:
            by_key.setdefault(event["key"], []).append(event)
    approvals = {}
    result = []
    for row in site.ledger.confirmed(snap["project"], start.timestamp(), end.timestamp()):
        run, key = row["run_id"], row["key"]
        if run not in approvals:
            v = site.app.get_state(thread(run)).values
            approvals[run] = {a["approval_id"]: a for a in v.get("approvals", [])}
        rec = approvals[run].get(row["approval_id"], {})
        if (rec.get("project") != snap["project"] or rec.get("run_id") != run or rec.get("key") != key
                or not {"facts", "body", "assignee_id"} <= rec.keys()
                or rec.get("sha") != row["sha"] or digest(rec) != row["sha"]):
            rec = {}
        sent = datetime.fromtimestamp(row["at"], ICT)
        covered = daily.covered(snap.get("activity_coverage", {}), sent)
        kind, note, event = classify(row, rec, issues.get(key), complete, covered, by_key.get(key, []))
        result.append({"key": key, "sent": sent, "kind": kind, "note": note, "event": event})
    return result
