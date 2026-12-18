"""One discussion per ticket, ordered by decision type then action urgency."""
from nippo.review import daily, delta, outcomes, rules, slips, workload
from nippo.sources import to_ict

TOPICS = ("Phân công", "Gỡ vướng", "Nghiệm thu", "Theo dõi")
QUESTIONS = ("Ai nhận việc và khi nào bắt đầu?", "Cần hỗ trợ gì để chốt ngày hoàn thành?",
             "Ai xác nhận bàn giao và còn thiếu gì?", "Cần cập nhật gì trước lần họp tới?")


def build(snap, state, cfg, waiting, changes, reminders, limit=10):
    end = to_ict(snap["fetched_at"])
    start, _ = daily.window_bounds(end, "7d")
    filters = state["filters"]
    issues = {i["key"]: i for i in snap["issues"] if rules.in_scope(i, filters) or i["key"] in waiting}
    reasons = {}

    def add(key, text):
        if key in issues:
            reasons.setdefault(key, []).append(text)

    priorities = {}
    for a in state.get("actions", []):
        priorities[a["key"]] = a["priority"]
        add(a["key"], a["reason"])
    for key in sorted(waiting):
        add(key, "Chờ bàn giao · " + issues[key]["status"])
    history, complete = slips.history(snap)
    for row in history:
        if row.flagged:
            add(row.key, f'Dời hạn {"" if complete else "ít nhất "}{row.postponements} lần ({row.net_days:+d} ngày)')
    people = workload.by_person(snap["issues"], cfg, filters, end.date())
    for pid, person in people.items():
        if pid is not None:
            for bucket in ("today", "tomorrow"):
                keys = person.deadlines.get(bucket, [])
                if len(keys) > 1:
                    for key in keys:
                        add(key, f"{len(keys)} ticket cùng hạn")
    for label in (delta.NEW, delta.ROLLOVER, *delta.FIELDS.values(), delta.APPEARED):
        for key in changes.get(label, {}):
            add(key, label)
    seen = set()
    for row in reminders:
        if row["key"] not in seen and row["kind"] == outcomes.UNCHANGED:
            add(row["key"], f'Chưa thấy thay đổi sau khi nhắc {row["sent"]:%d/%m}')
        seen.add(row["key"])

    # Prefer journal edits that support a slip or handoff over unrelated comments.
    evidence = {}
    for e in snap.get("activity", []):
        at = to_ict(e["created"])
        if start <= at <= end and snap.get("activity_coverage"):
            relevant = any(c["field"] == "limitDate" or (e["key"] in waiting and c["field"] == "status")
                           for c in e["changes"])
            evidence.setdefault(e["key"], []).append((relevant, at, e["id"]))

    def order(key):
        p = priorities.get(key, 8)
        topic = (0 if issues[key]["assignee_id"] is None else 2 if key in waiting or p == 6
                 else 1 if p <= 3 else 3)
        return topic, p, issues[key]["due"] or "9999", key

    rows = []
    for key in sorted(reasons, key=order)[:limit]:
        topic = order(key)[0]
        events = [(at, eid) for _, at, eid in sorted(evidence.get(key, []), reverse=True)]
        rows.append({"key": key, "topic": TOPICS[topic], "question": QUESTIONS[topic], "issue": issues[key],
                     "reason": " · ".join(reasons[key]), "events": events})
    return rows, len(reasons) - len(rows)
