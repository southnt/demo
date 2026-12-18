"""The facts of a project review, all decided by code: findings, who may be reminded, answers, previews.

The model never computes any of this. It only turns what the human typed into an Intent (brain.py) and writes the
summary; every number and every ticket list on the page comes from here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from collections import Counter
from datetime import date, datetime

from nippo.review import actions
from nippo.review.config import ProjectCfg
from nippo.sources import redact

# rule code → (Vietnamese label, Japanese field / label)
RULES = {
    "overdue": ("Trễ hạn", "期限超過"),
    "no_start": ("Thiếu ngày bắt đầu", "開始日"),
    "no_due": ("Thiếu hạn", "期限日"),
    "no_estimate": ("Thiếu estimate", "予定時間"),
}
DAY = 86400
GROUPS = ("issue", "person")
# Backlog's built-in statuses by id. Their names follow each user's language (未対応 / Open); filters use these.
BUILTIN_STATUS = {1: "Open", 2: "In Progress", 3: "Resolved", 4: "Closed"}
# ASCII edges, not \b: "P4の", "P2さん" are codes too (Japanese letters count as word characters for \b).
P_CODE = re.compile(r"(?<![A-Za-z0-9_])P(\d{1,3})(?![A-Za-z0-9_])")
# Nobody has started an Open ticket yet: it may still lack a start date, a due date and an estimate. Only overdue applies.
NOT_STARTED = ("Open",)
FIELD_RULES = ("no_start", "no_due", "no_estimate")


def _issue_date(issue: dict, field: str) -> str:
    value = issue.get(field)
    if value is None or value == "":
        return ""
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except (TypeError, ValueError):
        logging.getLogger(__name__).warning("Invalid %s on %s", field, issue["issueKey"])
        return ""


def norm_issue(it: dict) -> dict:
    """One Backlog issue as the review keeps it. The description and comments are never stored."""
    ms = it.get("milestone") or []
    first = ms[0] if ms and isinstance(ms[0], dict) else {}
    est = it.get("estimatedHours")
    a = it.get("assignee") or {}
    st = it.get("status") or {}
    return {
        "key": str(it["issueKey"]), "title": redact(it.get("summary"), limit=None),
        "type": str((it.get("issueType") or {}).get("name", "")), "status_id": st.get("id"),
        "status": BUILTIN_STATUS.get(st.get("id"), str(st.get("name", ""))),
        "assignee_id": a.get("id") if isinstance(a.get("id"), int) else None, "assignee": str(a.get("name", "")),
        "start": _issue_date(it, "startDate"), "due": _issue_date(it, "dueDate"),
        "estimate": float(est) if isinstance(est, (int, float)) and not isinstance(est, bool) else None,
        "milestone": redact(str(first.get("name", "")), limit=None),
        "milestone_due": _issue_date({**first, "issueKey": it["issueKey"]}, "releaseDueDate"),
        "updated": str(it.get("updated") or "")[:10],
    }


def facts(issue: dict) -> dict:
    """The fields a reminder is about; a send is refused if any changed since approval."""
    return {k: issue.get(k) for k in ("status", "assignee_id", "start", "due", "estimate")}


# ---------- people: real names stay here, the model sees P1, P2 … ----------

def fold(s: str) -> str:
    """Lower case without Vietnamese marks, one character per character (so positions stay aligned)."""
    out = []
    for ch in s:
        base = unicodedata.normalize("NFD", ch)[0].lower()
        out.append("d" if base == "đ" else base if len(base) == 1 else ch)
    return "".join(out)


# Capitalised phrases that are words, not people: a member named Việt, Bình, An, Chi … must not turn them into P-codes.
STOP_PHRASES = tuple(sorted({fold(w) for w in (
    "tiếng Việt", "tiếng Nhật", "tiếng Anh", "người Việt", "Việt Nam", "Nhật Bản", "Hà Nội", "Hồ Chí Minh",
    "Bình thường", "Thành viên", "Thành công", "An toàn", "Chi tiết", "Chi phí", "Dung lượng", "Hoàn thành",
    # commands typed without marks: "Chi xet In Progress" is "chỉ xét", "Dung gui" is "dừng gửi"
    "chỉ xét", "chỉ tính", "chỉ lấy", "chỉ giữ", "chỉ hiện", "dừng gửi", "dừng nhắc")},
    key=len, reverse=True))


def _part_ok(t: str) -> bool:
    """A name part worth matching alone: not digits; ASCII parts of 2 letters only when capitalised (Vu, An)."""
    if not t or t.isdigit():
        return False
    if t.isascii():
        return len(t) >= 3 or (len(t) == 2 and t[0].isupper())
    return len(t) >= 2


class Masker:
    """name ↔ P-code for a run's people. Codes follow the sorted id list, so a run keeps them stable."""

    def __init__(self, people: list[dict], *, aliases: list[dict] | None = None) -> None:
        self.people = sorted(({"id": p["id"], "name": str(p["name"])} for p in people), key=lambda p: p["id"])
        # Historical names share a member's code. New actors follow the member list.
        self.code: dict[int, str] = {}
        self.people.extend(aliases or [])
        for person in self.people:
            self.code.setdefault(person["id"], f"P{len(self.code) + 1}")
        self.by_code = {c: pid for pid, c in self.code.items()}
        self.name = {p["id"]: p["name"] for p in reversed(self.people)}
        # Two maps, each judged for ambiguity on its own: "Thành" (with marks) stays one person even when someone
        # else is "Thanh"; only a word typed without marks ("thanh") can be both.
        self.exact: dict[str, set[int]] = {}   # lower case, marks kept
        self.loose: dict[str, set[int]] = {}   # lower case, marks dropped (for words typed in plain ASCII)
        self.caps: dict[str, bool] = {}        # every person with this part writes it with a capital
        for p in self.people:
            name = unicodedata.normalize("NFC", p["name"]).strip()
            for part in {name, *(t for t in re.split(r"[\W_]+", name) if _part_ok(t))}:
                if not part:
                    continue
                for table, k in ((self.exact, part.lower()), (self.loose, fold(part))):
                    table.setdefault(k, set()).add(p["id"])
                self.caps[part.lower()] = self.caps.get(part.lower(), True) and part[0].isupper()
                self.caps[fold(part)] = self.caps.get(fold(part), True) and part[0].isupper()
        self.lengths = sorted({len(k) for k in self.loose}, reverse=True)

    def _codes(self, ids: set[int]) -> str:
        codes = [self.code[i] for i in sorted(ids)]
        return codes[0] if len(codes) == 1 else "(" + "/".join(codes) + ")"  # ambiguous: the model has to ask

    def mask(self, text: str, *, strict: bool = False) -> tuple[str, dict[str, str]]:
        """Replace known names with P-codes; return the text and what was replaced (typed → code, shown to the human).

        Strict mode for titles masks even lower-case matches and common phrases.
        A word matches a name as written (marks kept, any case) or, typed without marks, its unmarked form: "Bình"
        and "Binh" find Bình, but "chỉ" never becomes the person "Chi". A name written with a capital in Backlog must
        be typed with one ("An", "Dung"; not "an toàn", "dung lượng"); lower-case account names (quangnt) match in any
        case. Common capitalised phrases ("tiếng Việt", "Bình thường") are never names. A word two people share is
        masked as "(P3/P7)", so no real name reaches the model and the model asks which one."""
        text = unicodedata.normalize("NFC", text)
        folded, out, hits, i = fold(text), [], {}, 0

        def letter(c: str) -> bool:  # Japanese next to a Latin name is an edge: "Bìnhさん" is Bình + さん
            return (c.isalpha() if strict else c.isalnum()) and ord(c) < 0x3000

        def edge(a: int, b: int, cjk: bool) -> bool:
            return cjk or (not (a and letter(folded[a - 1])) and not (b < len(text) and letter(folded[b])))
        while i < len(text):
            stop = next((w for w in STOP_PHRASES if folded.startswith(w, i) and edge(i, i + len(w), False)), "")
            if stop and not strict:
                out.append(text[i:i + len(stop)])
                i += len(stop)
                continue
            for n in self.lengths:
                j = i + n
                typed = text[i:j]
                if len(typed) < n:
                    continue
                cjk = any(ord(c) >= 0x3000 for c in typed)  # Japanese has no spaces between words
                key = typed.lower()
                ids = self.exact.get(key) or (self.loose.get(folded[i:j]) if typed.isascii() else None)
                k = key if key in self.exact else folded[i:j]
                if not ids or not edge(i, j, cjk) or (not strict and not cjk and self.caps.get(k) and not typed[0].isupper()):
                    continue
                out.append(self._codes(ids))
                hits[typed] = self._codes(ids)
                i = j
                break
            else:
                out.append(text[i])
                i += 1
        return "".join(out), hits

    def unmask(self, text: str) -> str:
        """P-codes in model text → names, for display only."""
        return P_CODE.sub(lambda m: self.name.get(self.by_code.get(m.group(), -1), m.group()), text)

    def label(self, pid: int | None) -> str:
        return self.name.get(pid, "—") if pid is not None else "—"


def people_of(snapshot: dict) -> list[dict]:
    """Members, plus any assignee missing from the member list."""
    seen = {m["id"]: m for m in snapshot.get("members", []) if isinstance(m.get("id"), int)}
    for it in snapshot["issues"]:
        if it["assignee_id"] is not None and it["assignee_id"] not in seen:
            seen[it["assignee_id"]] = {"id": it["assignee_id"], "name": it["assignee"]}
    return list(seen.values())


# ---------- findings ----------

def default_filters(cfg: ProjectCfg) -> dict:
    return {"exclude_people": [], "exclude_keys": [], "exclude_types": [], "active_statuses": list(cfg.active_statuses),
            "enabled_rules": list(RULES), "group_by": "issue"}


def in_scope(it: dict, f: dict) -> bool:
    return (it["status"] in f["active_statuses"] and it["key"] not in f["exclude_keys"]
            and it["type"] not in f["exclude_types"]
            and (it["assignee_id"] is None or it["assignee_id"] not in f["exclude_people"]))


def next_actions(issues: list[dict], cfg: ProjectCfg, filters: dict, today: date) -> list[dict]:
    """Rank all active issues using the run's filters, which include the project defaults."""
    return actions.rank([it for it in issues if in_scope(it, filters)], today)


def due_windows(issues: list[dict], cfg: ProjectCfg, filters: dict, today: date) -> dict[str, list[str]]:
    """Group scoped ticket keys by calendar days from the run's ICT date, including healthy tickets."""
    groups: dict[str, list[str]] = {"overdue": [], "today": [], "tomorrow": [], "upcoming": []}
    for it in issues:
        if not in_scope(it, filters) or (days := actions.days_until(it["due"], today)) is None:
            continue
        if days <= 7:
            window = "overdue" if days < 0 else "today" if days == 0 else "tomorrow" if days == 1 else "upcoming"
            groups[window].append(it["key"])
    return groups


def flags(it: dict, today: date, rules: list[str]) -> tuple[list[str], dict]:
    out, detail = [], {}
    if "overdue" in rules and it["due"] and it["due"] < today.isoformat():
        out.append("overdue")
        detail["days_late"] = (today - date.fromisoformat(it["due"])).days
    if it["status"] in NOT_STARTED:
        return out, detail
    for code, fld in zip(FIELD_RULES, ("start", "due", "estimate")):
        if code in rules and (it[fld] is None or it[fld] == ""):  # 0 hours is an estimate
            out.append(code)
    return out, detail


def _recent(history: list[dict], now: float, secs: float) -> list[dict]:
    return [h for h in history if now - h["at"] < secs]


def nudge(it: dict, history: list[dict], cfg: ProjectCfg, now: float, lock: str) -> dict:
    """May this ticket's assignee get a reminder now? Code decides, from the send ledger and the config."""
    if it["assignee_id"] is None:
        return {"ok": False, "code": "unassigned", "text": "Chưa giao"}
    last = [h for h in history if h["key"] == it["key"]]
    if last and (age := now - max(h["at"] for h in last)) < cfg.limits.ticket_days * DAY:
        left = math.ceil((cfg.limits.ticket_days * DAY - age) / DAY)
        ago = "hôm nay" if age < DAY else f"{int(age // DAY)} ngày trước"
        return {"ok": False, "code": "cooldown", "text": f"Cooldown còn {left} ngày (đã nhắc {ago})"}
    if lock:
        return {"ok": False, "code": "locked", "text": "Khóa nhắc"}
    if cfg.limits.person_per_day and len([h for h in _recent(history, now, DAY)
                                          if h["assignee_id"] == it["assignee_id"]]) >= cfg.limits.person_per_day:
        return {"ok": False, "code": "person_limit", "text": f"Người này đã đủ {cfg.limits.person_per_day} lượt/24h"}
    if cfg.limits.project_per_day and len(_recent(history, now, DAY)) >= cfg.limits.project_per_day:
        return {"ok": False, "code": "project_limit", "text": f"Dự án đã đủ {cfg.limits.project_per_day} lượt/24h"}
    return {"ok": True, "code": "ok", "text": "Nhắc được"}


def scan(snapshot: dict, f: dict, cfg: ProjectCfg, today: date, history: list[dict], now: float,
         coverage_ok: bool) -> tuple[list[dict], dict]:
    """(findings rows, stats). Rows only for in-scope tickets with at least one rule hit."""
    lock = "" if coverage_ok else "chưa đọc đủ ticket"
    rows, scoped = [], [it for it in snapshot["issues"] if in_scope(it, f)]
    for it in scoped:
        hit, detail = flags(it, today, f["enabled_rules"])
        if hit:
            rows.append({**it, "flags": hit, "detail": detail, "nudge": nudge(it, history, cfg, now, lock)})
    rows.sort(key=lambda r: (-len(r["flags"]), r["key"]))
    by_rule = Counter(c for r in rows for c in r["flags"])
    sent_today = len(_recent(history, now, DAY))
    stats = {"open": len(snapshot["issues"]), "total": snapshot.get("total_all", len(snapshot["issues"])),
             "in_scope": len(scoped), "tickets": len(rows), "findings": sum(len(r["flags"]) for r in rows),
             "by_rule": {k: by_rule.get(k, 0) for k in RULES}, "unassigned": sum(r["assignee_id"] is None for r in rows),
             "nudgeable": sum(r["nudge"]["ok"] for r in rows),
             "people": len({r["assignee_id"] for r in rows if r["assignee_id"] is not None}),
             "sends_left": max(0, cfg.limits.project_per_day - sent_today) if cfg.limits.project_per_day else None}
    return rows, stats


def facts_hash(rows: list[dict], stats: dict) -> str:
    """What the summary depends on. group_by is not in it: regrouping does not call the model again."""
    core = [(r["key"], r["flags"], r["assignee_id"], r["status"]) for r in rows]
    return hashlib.sha256(json.dumps([core, stats["by_rule"], stats["in_scope"]], sort_keys=True).encode()).hexdigest()[:16]


def flag_text(r: dict) -> str:
    parts = []
    for c in r["flags"]:
        parts.append(f'trễ {r["detail"]["days_late"]} ngày' if c == "overdue" else RULES[c][0].lower())
    return ", ".join(parts)


# ---------- changes: apply, preview ----------

def apply_change(f: dict, ch: dict, base: dict) -> dict:
    """New filters from a resolved Change (ids, keys, exact names). Nothing about sending can be in `ch`."""
    out = json.loads(json.dumps(base if ch.get("reset") else f))
    out["exclude_people"] = sorted((set(out["exclude_people"]) | set(ch.get("exclude_people", [])))
                                   - set(ch.get("include_people", [])))
    out["exclude_keys"] = sorted(set(out["exclude_keys"]) | set(ch.get("exclude_keys", [])))
    out["exclude_types"] = sorted(set(out["exclude_types"]) | set(ch.get("exclude_types", [])))
    for k in ("active_statuses", "enabled_rules"):
        if ch.get(k):
            out[k] = list(ch[k])
    if ch.get("group_by") in GROUPS:
        out["group_by"] = ch["group_by"]
    return out


def preview(old_rows: list[dict], new_rows: list[dict]) -> dict:
    """What a change would do to the findings, computed before the human says yes."""
    old, new = {r["key"]: r for r in old_rows}, {r["key"]: r for r in new_rows}
    gone, added = sorted(old.keys() - new.keys()), sorted(new.keys() - old.keys())
    d_find = sum(len(r["flags"]) for r in new_rows) - sum(len(r["flags"]) for r in old_rows)
    return {"tickets": len(new) - len(old), "findings": d_find, "removed": gone, "added": added}


def preview_text(p: dict) -> str:
    def sign(n: int) -> str:
        return f"+{n}" if n > 0 else str(n).replace("-", "−")
    s = f'{sign(p["findings"])} vấn đề · {sign(p["tickets"])} ticket'
    if p["removed"]:
        s += f' · bỏ: {", ".join(p["removed"][:12])}{" …" if len(p["removed"]) > 12 else ""}'
    if p["added"]:
        s += f' · thêm: {", ".join(p["added"][:12])}'
    return s


# ---------- the human picked tickets: keep the ones that may be reminded ----------

def validate(picked: list[str], rows: list[dict], history: list[dict], cfg: ProjectCfg, now: float) -> tuple[list, list]:
    """(accepted keys, rejected [{key, reason}]). Quotas count the picks themselves too."""
    by_key, acc, rej = {r["key"]: r for r in rows}, [], []
    per_person = Counter(h["assignee_id"] for h in _recent(history, now, DAY))
    left = cfg.limits.project_per_day - len(_recent(history, now, DAY))
    for key in dict.fromkeys(picked):
        r = by_key.get(key)
        if r is None:
            rej.append({"key": key, "reason": "không còn trong danh sách vấn đề"})
        elif not r["nudge"]["ok"]:
            rej.append({"key": key, "reason": r["nudge"]["text"]})
        elif cfg.limits.person_per_day and per_person[r["assignee_id"]] >= cfg.limits.person_per_day:
            rej.append({"key": key, "reason": f"{r['assignee']} sẽ vượt {cfg.limits.person_per_day} comment/24h"})
        elif cfg.limits.project_per_day and left <= 0:
            rej.append({"key": key, "reason": f"dự án sẽ vượt {cfg.limits.project_per_day} comment/24h"})
        else:
            acc.append(key)
            per_person[r["assignee_id"]] += 1
            left -= 1
    return acc, rej


# ---------- questions: four kinds, answered by code ----------

def _people_rows(rows: list[dict], rule: str | None, pid: int | None) -> list[dict]:
    return [r for r in rows if (not rule or rule in r["flags"]) and (pid is None or r["assignee_id"] == pid)]


def title_hit(title: str | None, words: list[str]) -> bool:
    """A title contains one of the words, ignoring case and Vietnamese marks."""
    t = fold(title or "")
    return any(fold(w) in t for w in words)


def search_hits(q: dict, rows: list[dict], snapshot: dict) -> list[dict]:
    """Open tickets whose title has one of the words, for one person if asked; with a rule, only tickets it flags."""
    found = {r["key"]: r for r in rows}
    return [i for i in snapshot["issues"] if title_hit(i["title"], q.get("title_words") or [])
            and (q.get("person_id") is None or i["assignee_id"] == q["person_id"])
            and (not q.get("rule") or q["rule"] in found.get(i["key"], {}).get("flags", []))]


def open_rows(q: dict, snapshot: dict) -> list[dict]:
    """Every ticket not closed that was read (scope 'open'), for one person / title words if asked."""
    return [i for i in snapshot["issues"] if (q.get("person_id") is None or i["assignee_id"] == q["person_id"])
            and (not q.get("title_words") or title_hit(i["title"], q["title_words"]))]


def _search(q: dict, rows: list[dict], snapshot: dict, f: dict, m: Masker) -> str:
    words = q.get("title_words") or []
    said = ", ".join(f"“{w}”" for w in words)
    found = {r["key"]: r for r in rows}
    hits = search_hits(q, rows, snapshot)
    rule = f' {RULES[q["rule"]][0].lower()}' if q.get("rule") else ""
    if not hits:
        return f"Không có ticket chưa đóng nào{rule} có tiêu đề chứa {said}."
    def one(i: dict) -> str:
        note = flag_text(found[i["key"]]) if i["key"] in found else "không vấn đề" if in_scope(i, f) else "ngoài phạm vi review"
        title = i["title"] if len(i["title"]) <= 70 else i["title"][:69] + "…"
        return f'{i["key"]} {title} ({i["status"]}, {m.label(i["assignee_id"])}; {note})'
    bad = sum(1 for i in hits if i["key"] in found)
    if rule:
        return (f"{len(hits)} ticket{rule} có tiêu đề chứa {said}:" + "".join("\n• " + one(i) for i in hits[:20])
                + ("\n…" if len(hits) > 20 else ""))
    return (f"{len(hits)} ticket chưa đóng có tiêu đề chứa {said}, {bad} ticket có vấn đề:"
            + "".join("\n• " + one(i) for i in hits[:20]) + ("\n…" if len(hits) > 20 else ""))


def _open_answer(q: dict, rows: list[dict], snapshot: dict, f: dict, m: Masker) -> str:
    """Count / list over every ticket not closed, not only the ones with findings."""
    hits, found = open_rows(q, snapshot), {r["key"] for r in rows}
    who = f" của {m.label(q['person_id'])}" if q.get("person_id") is not None else ""
    words = (" có tiêu đề chứa " + ", ".join(f"“{w}”" for w in q["title_words"])) if q.get("title_words") else ""
    scoped, bad = sum(in_scope(i, f) for i in hits), sum(i["key"] in found for i in hits)
    head = (f"{len(hits)} ticket chưa đóng{who}{words} (đã đọc {len(snapshot['issues'])} ticket chưa đóng); "
            f"trong phạm vi review {scoped}, có vấn đề {bad}")
    if q.get("type") == "count":
        return head + "."
    return head + ":" + "".join(f'\n• {i["key"]} {i["title"][:60]} ({i["status"]}, {m.label(i["assignee_id"])})'
                                for i in hits[:20]) + ("\n…" if len(hits) > 20 else "")


def answer(q: dict, rows: list[dict], snapshot: dict, f: dict, today: date, m: Masker) -> str:
    kind, rule, pid = q.get("type"), q.get("rule"), q.get("person_id")
    what = RULES[rule][0].lower() if rule else "có vấn đề"
    if kind == "explain_ticket":
        it = next((i for i in snapshot["issues"] if i["key"] == q.get("key")), None)
        if it is None:
            return f'Không có ticket {q.get("key")} trong các ticket chưa đóng đã đọc.'
        vals = (f'trạng thái {it["status"]} · người phụ trách {m.label(it["assignee_id"])} · bắt đầu {it["start"] or "—"} · '
                f'hạn {it["due"] or "—"} · estimate {"—" if it["estimate"] is None else f"{it['estimate']:g}h"}')
        if not in_scope(it, f):
            return f'{it["key"]}: {vals}. Ticket này đang nằm ngoài phạm vi review (bộ lọc hiện tại).'
        hit, detail = flags(it, today, f["enabled_rules"])
        if not hit:
            why_not = " (ticket Open chưa bắt đầu: chưa cần ngày bắt đầu, hạn, estimate)" if it["status"] in NOT_STARTED else ""
            return f'{it["key"]}: {vals}. Không vi phạm luật nào{why_not}.'
        why = {"overdue": f'hạn {it["due"]} đã qua {detail.get("days_late")} ngày mà trạng thái vẫn là {it["status"]}',
               "no_start": "trường Ngày bắt đầu trống", "no_due": "trường Hạn trống",
               "no_estimate": "trường Estimate trống (0 giờ vẫn tính là có)"}
        return f'{it["key"]}: {vals}. Bị đánh dấu vì ' + "; ".join(why[c] for c in hit) + ". (Luật do code kiểm, không do model.)"
    if kind == "search":
        return _search(q, rows, snapshot, f, m)
    if q.get("scope") == "open" and not rule and kind in ("count", "list"):
        return _open_answer(q, rows, snapshot, f, m)
    hits = _people_rows(rows, rule, pid)
    if q.get("title_words"):
        hits = [r for r in hits if title_hit(r.get("title"), q["title_words"])]
        what += " có tiêu đề chứa " + ", ".join(f"“{w}”" for w in q["title_words"])
    if kind == "count":
        who = f" của {m.label(pid)}" if pid is not None else ""
        return f"{len(hits)} ticket {what}{who}" + (f': {", ".join(r["key"] for r in hits[:20])}' if hits else "") + "."
    if kind == "rank_people":
        cnt = Counter(r["assignee_id"] for r in hits if r["assignee_id"] is not None)
        if not cnt:
            return f"Không ai có ticket {what}."
        lines = [f'{m.label(p)}: {n} ticket ({", ".join(r["key"] for r in hits if r["assignee_id"] == p)})'
                 for p, n in cnt.most_common(5)]
        return f"Xếp theo số ticket {what}:" + "".join("\n• " + ln for ln in lines)
    if kind == "list":
        if not hits:
            return f"Không có ticket {what}."
        return f"{len(hits)} ticket {what}:" + "".join(f'\n• {r["key"]} {r["title"][:60]} ({m.label(r["assignee_id"])}, {flag_text(r)})'
                                                    for r in hits[:20]) + ("\n…" if len(hits) > 20 else "")
    return "Agent chưa trả lời được câu hỏi này."
