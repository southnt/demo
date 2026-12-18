"""Pin one complete historical fetch. Reapply the current filters to both dates."""
from datetime import date

from nippo.review import rules
from nippo.review.source import SourceError, load_snapshot
from nippo.sources import to_ict

GONE = "Không còn trong danh sách chưa đóng"
NEW = "Mới có vấn đề"
FIXED = "Hết vấn đề"
APPEARED = "Ticket mới xuất hiện"
ROLLOVER = "Trễ hạn vì sang ngày mới"
SCOPE = "Đổi phạm vi"
FIELDS = {"due": "Đổi hạn", "assignee_id": "Đổi người phụ trách", "status": "Đổi trạng thái"}
RAW = (*FIELDS, "assignee", "start", "estimate", "type")
FILTERS = ("active_statuses", "enabled_rules", "exclude_types", "exclude_people", "exclude_keys")


def differences(old: dict, current: dict) -> dict:
    a, b = ({i["key"]: i for i in snap["issues"]} for snap in (old, current))
    result = {}
    for key in sorted(a.keys() | b.keys()):
        if key not in a or key not in b:
            result[key] = {"present": [key in a, key in b]}
            continue
        edits = {f: [a[key].get(f), b[key].get(f)] for f in RAW if a[key].get(f) != b[key].get(f)}
        if edits:
            result[key] = edits
    return result


def run_ids(saver) -> set[str]:
    if hasattr(saver, "conn"):
        with saver.lock:
            ids = saver.conn.execute("SELECT DISTINCT thread_id FROM checkpoints WHERE thread_id LIKE 'project-review:%'").fetchall()
        return {tid.removeprefix("project-review:") for tid, in ids}
    return {run for cp in saver.list(None) if (run := cp.checkpoint["channel_values"].get("run_id"))}


def compare(saver, state: dict, current: dict) -> dict:
    from nippo.review.graph import thread

    if "comparison" in state:
        return state["comparison"]
    if saver is None:
        return {}
    # A fork may start immediately before compare, even on a first-ever review.
    for cp in saver.list(thread(state["run_id"])):
        v = cp.checkpoint["channel_values"]
        if "comparison" in v and v.get("snapshot_hash") == state["snapshot_hash"]:
            return v["comparison"]
    best = None
    for run in sorted(run_ids(saver) - {state["run_id"]}):
        cp = saver.get(thread(run))
        v = cp["channel_values"] if cp else {}
        if (v.get("run_id") != run or v.get("project") != state["project"]
                or not v.get("coverage", {}).get("complete")):
            continue
        try:
            old = load_snapshot(v["snapshot"], v["snapshot_hash"])
            at = to_ict(old["fetched_at"])
            if (old["project"] == current["project"] and old.get("project_id") == current.get("project_id")
                    and at < to_ict(current["fetched_at"]) and (best is None or at > best[0])):
                best = at, run, old
        except (OSError, KeyError, ValueError, SourceError):
            continue
    if best is None:
        return {}
    _, run, old = best
    return {"run_id": run, "fetched_at": old["fetched_at"], "changes": differences(old, current)}


def stamp(comp: dict) -> str:
    return f'So với lượt {to_ict(comp["fetched_at"]):%d/%m %H:%M} ICT'


def problems(it: dict, filters: dict, day: date) -> list:
    return rules.flags(it, day, filters["enabled_rules"])[0] if rules.in_scope(it, filters) else []


def describe(flags: list) -> str:
    return ", ".join(rules.RULES[f][0] for f in flags) or "Không có vấn đề"


def groups(state: dict, snap: dict, previous: dict) -> dict:
    comp, filters = state["comparison"], state["filters"]
    before, now = (to_ict(s["fetched_at"]).date() for s in (comp, snap))
    out = {name: {} for name in (NEW, FIXED, ROLLOVER, *FIELDS.values(), APPEARED, GONE, SCOPE)}
    for key, edits in comp["changes"].items():
        if edits.get("present") == [True, False] and state["coverage"]["complete"]:
            out[GONE][key] = "Có trong danh sách → Không còn"
    for it in snap["issues"]:
        key = it["key"]
        edits = comp["changes"].get(key, {})
        if "present" in edits:
            out[APPEARED][key] = "Chưa có → " + it["status"]
            continue
        old = {**it, **{k: pair[0] for k, pair in edits.items()}}
        for field, label in FIELDS.items():
            if field in edits:
                a, b = edits[field]
                if field == "assignee_id":
                    a, b = (f'{i["assignee"]} (#{i["assignee_id"]})' if i["assignee_id"] is not None
                            else "Chưa giao" for i in (old, it))
                out[label][key] = f'{a or "—"} → {b or "—"}'
        if previous and rules.in_scope(old, previous) != rules.in_scope(old, filters):
            out[SCOPE][key] = "Ngoài → Trong" if rules.in_scope(old, filters) else "Trong → Ngoài"
        if rules.in_scope(old, filters) != rules.in_scope(it, filters):
            transition = "Ngoài → Trong" if rules.in_scope(it, filters) else "Trong → Ngoài"
            prior = out[SCOPE].get(key)
            out[SCOPE][key] = (f"Bộ lọc · {prior}. " if prior else "") + "Dữ liệu đổi · " + transition
            continue
        a, b = problems(old, filters, before), problems(it, filters, now)
        if bool(a) != bool(b):
            out[NEW if b else FIXED][key] = f"{describe(a)} → {describe(b)}"
        if "overdue" in b and "overdue" not in a and "due" not in edits:
            out[ROLLOVER][key] = f"Hạn {it['due']} · Chưa trễ → Trễ hạn"
    return out
