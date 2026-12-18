"""Safe Backlog activity projection and deterministic, snapshot-relative ticket totals."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import date, datetime, timedelta

from nippo.review.brain import DailySummary
from nippo.review.rules import BUILTIN_STATUS, Masker, fold
from nippo.sources import ICT, has_secret, redact, to_ict

WINDOWS = {"24h": "24h qua", "today": "Hôm nay", "yesterday": "Hôm qua", "7d": "7 ngày"}
CATEGORIES = ("touched", "done", "started", "due_changed", "reopened", "created")
EVENTS = {1: "created", 2: "updated", 3: "commented", 50: "related"}
LABELS = {
    "created": "Tạo mới", "updated": "Cập nhật", "commented": "Bình luận",
    "related": "Liên kết ticket", "other": "Hoạt động khác",
    "started": "Bắt đầu", "reopened": "Mở lại", "custom": "Chuyển trạng thái",
    "added": "Đặt hạn", "removed": "Bỏ hạn", "postponed": "Dời hạn", "advanced": "Rút ngắn hạn",
}


def status_names(issues: list[dict]) -> dict[int, str]:
    """Resolve custom IDs from the same project's snapshot only."""
    return {**BUILTIN_STATUS, **{it["status_id"]: it["status"] for it in issues
                                if it.get("status_id") and it.get("status")}}


def _date(value: str | None) -> str | None:
    return date.fromisoformat(value[:10]).isoformat() if value else None


def classify_change(change: dict) -> dict | None:
    """Only status IDs and calendar dates may survive a field edit."""
    field = change.get("field")
    old, new = change.get("old_value"), change.get("new_value")
    if field == "status":
        if not all(str(v).isdecimal() for v in (old, new)):
            return None
        old, new = int(old), int(new)
        if new in (3, 4):
            kind = "done"
        elif old in (3, 4):
            kind = "reopened"
        elif (old, new) == (1, 2):
            kind = "started"
        else:
            kind = "custom"
    elif field == "limitDate":
        old, new = _date(old), _date(new)
        if not old or not new:
            kind = "added" if new else "removed"
        else:
            kind = "postponed" if new > old else "advanced"
    else:
        return None
    if old == new:
        return None
    return {"field": field, "kind": kind, "old": old, "new": new}


def project_event(row: dict, project_key: str | None = None) -> dict:
    """Project an activity without copying arbitrary content, user or change fields."""
    content, actor = row.get("content") or {}, row.get("createdUser") or {}
    typ = int(row["type"])
    number = content.get("keyId" if typ == 50 else "key_id")
    prefix = project_key or row["project"].get("projectKey")
    key = f"{prefix}-{int(number)}" if prefix and str(number).isdecimal() else ""
    changes = []
    comment = content.get("comment")
    cid = comment.get("id") if isinstance(comment, dict) else None
    if typ == 2:
        changes = [item for edit in content.get("changes") or [] if (item := classify_change(edit))]
    return {
        **({"comment_id": cid} if isinstance(cid, int) else {}),
        "id": int(row["id"]), "type": typ, "kind": EVENTS.get(typ, "other"),
        "created": to_ict(row["created"]).isoformat(),
        "actor_id": actor.get("id") if isinstance(actor.get("id"), int) else None,
        "actor": redact(actor.get("name")), "key": key,
        "issue_id": content.get("id") if isinstance(content.get("id"), int) else None,
        "title": redact(content.get("summary"), limit=None), "changes": changes,
    }


def window_bounds(as_of: datetime, window: str = "24h") -> tuple[datetime, datetime]:
    """Inclusive ICT bounds, with yesterday ending just before today's midnight."""
    end = as_of.astimezone(ICT)
    midnight = end.replace(hour=0, minute=0, second=0, microsecond=0)
    day = timedelta(days=1)
    return {
        "24h": (end - day, end),
        "today": (midnight, end),
        "yesterday": (midnight - day, midnight - timedelta(microseconds=1)),
        "7d": (midnight - 6 * day, end),
    }[window]


def covered(coverage: dict, start: datetime) -> bool:
    """A truncated space feed can still cover a shorter interval."""
    oldest = coverage.get("oldest")
    return bool(coverage.get("complete") or (oldest and to_ict(oldest) < start))


def _transition(change: dict, names: dict[int, str]) -> str:
    old, new, kind = change["old"], change["new"], change["kind"]
    if change["field"] == "status":
        label = ("Đã xử lý" if new == 3 else "Đã đóng") if kind == "done" else LABELS[kind]
        old, new = (names.get(i, f"Trạng thái #{i}") for i in (old, new))
    else:
        label = LABELS[kind]
    return f"{label} · {old or '—'} → {new or '—'}"


def aggregate(events: list[dict], window: tuple[datetime, datetime], names: dict[int, str] | None = None) -> dict:
    """Replay changes in time/ID order. Reopening cancels completion but preserves evidence."""
    start, end = window
    tickets: dict[str, set[str]] = {category: set() for category in CATEGORIES}
    custom: dict[str, set[str]] = {}
    evidence: dict[str, list[dict]] = {}
    for event in sorted(events, key=lambda e: (to_ict(e["created"]), e["id"])):
        if not start <= to_ict(event["created"]) <= end:
            continue
        key, kind = event["key"], event["kind"]
        counted = key and kind not in ("other", "related")
        if counted:
            tickets["touched"].add(key)
            if kind == "created":
                tickets["created"].add(key)
        for change in event["changes"] or [None]:
            category = kind
            if change:
                category = "due_changed" if change["field"] == "limitDate" else change["kind"]
                if counted and change["field"] == "status" and change["new"] not in BUILTIN_STATUS:
                    target = change["new"]
                    custom.setdefault((names or {}).get(target, f"Trạng thái #{target}"), set()).add(key)
                if counted and category in tickets:
                    tickets[category].add(key)
                    if category == "reopened":
                        tickets["done"].discard(key)
            evidence.setdefault(key, []).append({
                "id": event["id"], "time": event["created"], "actor": event["actor"],
                "title": event["title"][:80], "category": category,
                "text": _transition(change, names or BUILTIN_STATUS) if change else LABELS[kind],
            })
    return {"custom": {name: sorted(keys) for name, keys in custom.items()},
            "counts": {k: len(v) for k, v in tickets.items()},
            "tickets": {k: sorted(v) for k, v in tickets.items()}, "evidence": evidence}


_PRIORITY = ("done", "reopened", "due_changed", "started", "created", "touched")
SUMMARY_VERSION = 5


def summary_hash(payload: dict) -> str:
    """Bind reuse to exactly the versioned input the model sees."""
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _event_codes(event: dict) -> list[str]:
    """Keep transitions in replay order, without free-form edits."""
    codes = []
    for change in event["changes"]:
        kind = change["kind"]
        if kind == "done":
            kind = "resolved" if change["new"] == 3 else "closed"
        elif change["field"] == "limitDate":
            kind = "due_" + kind
        codes.append(kind)
    return codes or [event["kind"]]


def summary_masker(snap: dict, masker: Masker) -> Masker:
    """Include historical aliases in both input masking and output checks."""
    events = snap.get("activity", [])
    issues = snap["issues"]
    # Backlog IDs are positive. A missing ID still needs masking in free text.
    anonymous: dict[str, int] = {}

    def actor_id(event: dict) -> int | None:
        if event["actor_id"] is not None or not event["actor"]:
            return event["actor_id"]
        return anonymous.setdefault(event["actor"], -len(anonymous) - 1)

    aliases = [{"id": actor_id(e), "name": e["actor"]} for e in events if e["actor"] or e["actor_id"] is not None]
    aliases.extend({"id": it["assignee_id"], "name": it["assignee"]} for it in issues
                   if it["assignee_id"] is not None and it["assignee"])
    return Masker(masker.people, aliases=aliases)


def summary_input(snap: dict, window: str, actions: list[dict], masker: Masker) -> dict:
    """Project only ticket evidence. Totals cover the whole interval before sampling."""
    as_of = to_ict(snap["fetched_at"])
    bounds = window_bounds(as_of, window)
    start, end = bounds
    events = snap.get("activity", [])
    result = aggregate(events, bounds)
    tickets = result["tickets"]
    keys = list(dict.fromkeys(key for category in _PRIORITY for key in tickets[category]))
    groups: dict[str, list[dict]] = {key: [] for key in keys[:30]}
    issues = {it["key"]: it for it in snap["issues"]}
    names = summary_masker(snap, masker)
    statuses = status_names(snap["issues"])
    latest_status = {}
    for event in sorted(events, key=lambda e: (to_ict(e["created"]), e["id"])):
        key = event["key"]
        if key not in groups or event["kind"] in ("related", "other"):
            continue
        for change in event["changes"]:
            if change["field"] == "status":
                latest_status[key] = statuses.get(change["new"], "")
        if start <= to_ict(event["created"]) <= end:
            groups[key].append(event)

    def clean(value: str) -> str:
        text = re.sub(r"(?:https?://|www\.)\S+|\S+@\S+", "", redact(value, limit=None), flags=re.IGNORECASE)
        return names.mask(text, strict=True)[0][:100]

    anonymous = {p["name"]: p["id"] for p in names.people if p["id"] < 0}
    facts = []
    for index, (key, rows) in enumerate(groups.items(), 1):
        issue = issues.get(key, {})
        due = {}
        transitions = []
        for event in rows:
            transitions.extend(_event_codes(event))
            for change in event["changes"]:
                if change["field"] == "limitDate":
                    due = {"old_due": change["old"], "new_due": change["new"]}
        latest = rows[-1]
        actor_id = latest["actor_id"] if latest["actor_id"] is not None else anonymous.get(latest["actor"])
        facts.append({"id": f"F{index}", "key": key,
                      "title": {"untrusted_data": clean(issue.get("title") or latest["title"])},
                      "actor": names.code.get(actor_id), "events_in_window": transitions, **due,
                      "current_state": {"status": clean(issue.get("status") or latest_status.get(key, ""))}})
    counts = result["counts"]
    counts["tickets_touched"] = counts.pop("touched")
    coverage = {"activities": "complete" if covered(snap.get("activity_coverage", {}), start) else "partial",
                "issues": "complete" if len(issues) >= snap.get("total_open", len(issues)) else "partial"}
    payload = {"version": SUMMARY_VERSION, "language": "vi",
               "window": {"name": window, "from": start.isoformat(), "to": end.isoformat()},
               "coverage": coverage, "counts": counts, "facts": facts, "subset": len(keys) > len(facts)}
    if end == as_of:
        payload["actions"] = [
            {"id": f"A{i}", "key": a["key"], "owner": names.code.get(a["assignee_id"]),
             "reason": a["reason"], "action": a["action"], "due_based": a["priority"] in (1, 2, 3, 7)}
            for i, a in enumerate(actions[:5], 1)]
        payload["subset"] |= len(actions) > 5
    return payload


_PRIVATE = re.compile(r"@|\b\w+://|\bwww\.|\b[\w-]+\.[a-z]{2,}\b|p\d+|\b[a-z][\w]*-\d+", re.IGNORECASE)

# Compare aligned tokens so a missing accent in one phrase never changes
# how a different phrase on the same line is interpreted.
_PHRASES = {
    "closed": ("đóng", "closed"),
    "completed": ("đã xử lý", "xong", "hoàn tất", "hoàn thành", "giải quyết", "done", "resolved"),
    "reopened": ("mở lại",),
    "created": ("tạo mới",),
    "started": ("bắt đầu",),
    "due_change": ("dời", "đổi hạn", "đẩy hạn", "rút hạn", "rút ngắn hạn", "đặt hạn", "bỏ hạn"),
    "overdue": ("trễ", "quá hạn"),
    "deadline": ("hạn", "deadline"),
    "upcoming": ("hạn sau",),
    "banned": ("nghiệm thu", "toàn bộ", "tất cả"),
}
_HOMOGRAPHS = {"đồng", "động", "đổi", "dõi", "đội", "đợi", "đời", "hàng", "hàn", "hẳn", "hắn", "trẻ"}


def _claims(words: str) -> set[str]:
    tokens = re.findall(r"\w+", words)
    plain = [fold(token) for token in tokens]
    found = set()
    for claim, phrases in _PHRASES.items():
        for phrase in phrases:
            expected = phrase.split()
            folded = fold(phrase).split()
            for i in range(len(tokens) - len(expected) + 1):
                end = i + len(expected)
                if plain[i:end] != folded:
                    continue
                if all(actual == target or actual not in _HOMOGRAPHS
                       for actual, target in zip(tokens[i:end], expected)):
                    found.add(claim)
                    break
    return found


_NUMBER = re.compile(r"\d+(?:[-/.:,]\d+)*")
_UNIT = re.compile(r"\s+(ngay|muc|hang muc|tickets?|cong viec|viec|loi|phieu)\b")
_DIRECTION = re.compile(r"\b(?:tu|sang|ve|xuong)\b|→")


def _date_forms(value: str | None) -> set[str]:
    if not value:
        return set()
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return set()
    return {value} | {f"{day}/{month}{year}" for day in (str(d.day), f"{d.day:02}")
                      for month in (str(d.month), f"{d.month:02}") for year in ("", f"/{d.year}")}


def _numbers_supported(words: str, refs: list[dict], count: int) -> bool:
    if not re.search(r"\d", words):
        return True
    plain = fold(words)
    dates = []
    pairs = [(_date_forms(r.get("old_due")), _date_forms(r.get("new_due"))) for r in refs
             if any(code.startswith("due_") for code in r.get("events_in_window", []))]
    durations = {match[1] for r in refs if r["id"].startswith("A")
                 if (match := re.fullmatch(r"(?:Trễ|Hạn sau) (\d+) ngày", r.get("reason", "")))}
    for match in _NUMBER.finditer(plain):
        number = match[0]
        if match.start() and plain[match.start() - 1] in "+-−":
            return False
        if match.start() and plain[match.start() - 1].isalnum():
            return False
        if match.end() < len(plain) and plain[match.end()].isalnum():
            return False
        unit = _UNIT.match(plain, match.end())
        if unit:
            if unit[1] == "ngay":
                if number not in durations:
                    return False
            elif number != str(count):
                return False
        elif any(number in old or number in new for old, new in pairs):
            dates.append(number)
        else:
            return False
    if len(dates) >= 2 and _DIRECTION.search(plain):
        # "từ 31/12 xuống 26/12; từ 22/12 xuống 16/12": read dates as (old, new) pairs, each a cited change
        return len(dates) % 2 == 0 and all(any(a in old and b in new for old, new in pairs)
                                           for a, b in zip(dates[::2], dates[1::2], strict=True))
    return True


def _completed(fact: dict, close: bool = False) -> bool:
    for code in reversed(fact.get("events_in_window", [])):
        if code == "reopened":
            break
        if code == "closed" or (not close and code == "resolved"):
            return True
    return False


def _supported_claims(ref: dict) -> set[str]:
    events = ref.get("events_in_window", [])
    supported = set(events) & {"started", "created", "reopened"}
    if _completed(ref):
        supported.add("completed")
    if _completed(ref, close=True):
        supported.add("closed")
    if any(code.startswith("due_") for code in events):
        supported.update(("due_change", "deadline"))
    if ref["id"].startswith("A"):
        reason = ref.get("reason", "")
        if reason.startswith("Trễ"):
            supported.update(("overdue", "deadline"))
        if reason.startswith("Hạn sau "):
            supported.add("upcoming")
        if ref.get("due_based") or reason.startswith("Hạn "):
            supported.add("deadline")
    return supported


def validate_summary(summary: DailySummary, payload: dict, names: Masker) -> list[dict]:
    """Discard unsupported claims independently and derive links only from citations."""
    supplied = {item["id"]: item for item in payload["facts"] + payload.get("actions", [])}
    lines = []
    for line in summary.lines:
        text = unicodedata.normalize("NFC", line.text.strip())
        if not text or len(line.text) > 220 or has_secret(text) or _PRIVATE.search(text) or names.mask(text, strict=True)[1]:
            continue
        ids = set(line.fact_ids)
        if not ids or len(ids) != len(line.fact_ids) or not ids <= supplied.keys():
            continue
        refs = [supplied[i] for i in line.fact_ids]
        words = re.sub(r"\blí\b", "lý", " ".join(text.lower().split()))
        claims = _claims(words)
        if line.kind == "done":
            claims.add("completed")
        elif claims & {"closed", "completed"}:
            continue
        if line.kind == "follow_up" and not all(i.startswith("A") for i in ids):
            continue
        supported: dict[str, set[str]] = {}
        for ref in refs:
            supported.setdefault(ref["key"], set()).update(_supported_claims(ref))
        if not all(claims <= evidence for evidence in supported.values()):
            continue
        if not _numbers_supported(words, refs, len(supported)):
            continue
        result = {"kind": line.kind, "text": text, "keys": list(supported)}
        if line.kind != "follow_up" and any(i.startswith("A") for i in ids):
            result["action_keys"] = [r["key"] for r in refs if r["id"].startswith("A")]
            result["event_keys"] = [r["key"] for r in refs if r["id"].startswith("F")]
        lines.append(result)
    return lines


def template_summary(payload: dict) -> list[dict]:
    """A deterministic digest with links, including an explicit empty interval."""
    if not payload["facts"]:
        return [{"kind": "progress", "text": "Không có hoạt động ticket trong dữ liệu đã đọc.", "keys": []}]
    lines = []
    for fact in payload["facts"][:4]:
        events = fact["events_in_window"]
        if _completed(fact):
            kind, text = "done", "Đã đóng." if _completed(fact, close=True) else "Đã xử lý."
        elif "reopened" in events:
            kind, text = "change", "Đã mở lại."
        elif any(e.startswith("due_") for e in events):
            kind, text = "change", "Đã thay đổi hạn."
        elif "started" in events:
            kind, text = "progress", "Đã bắt đầu."
        else:
            kind, text = "progress", "Đã tạo mới." if "created" in events else "Có hoạt động."
        lines.append({"kind": kind, "text": text, "keys": [fact["key"]]})
    for action in payload.get("actions", [])[:1]:
        lines.append({"kind": "follow_up", "text": action["action"], "keys": [action["key"]]})
    return lines
