"""Project review as one LangGraph graph. 12 nodes, 2 pauses for the human.

    scope → fetch → compare → scan → brief (only if facts changed) → review ⏸
    review → understand → answer → review
                        → confirm ⏸ → apply_change → scan
    review → validate → record → review
The work column shows, per ticket that may be reminded, a comment pre-filled from a reviewed template (compose.py); the
human edits it in place and presses 📤. That press is the human decision: `review` resumes with {key, body}, `validate`
re-checks the ticket and the limits, `record` writes an immutable approval of exactly that text, and the run goes back
to `review` (it stays open; a new run is ＋ Lượt mới). The server then sends that one approval (send.py), outside the graph.
Interrupt nodes (review, confirm) re-run from the top on resume: their payload is built from state only and nothing is
written before interrupt(). Code decides facts, recipients and limits; the model only runs in `understand`, `brief` and
a daily summary or an `investigate` answer (one digest of the Google Chat messages code read), and each falls back to code if it fails.
Nothing here sends.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from nippo.graph import clean_text
from nippo.review import activity, config, daily, delta, investigate, rules
from nippo.review.answer_ja import (
    JA_FALLBACK,
    JA_NOOP,
    JA_UNSUPPORTED,
    answer_ja,
    is_japanese,
)
from nippo.review.brain import Intent, ScriptedBrain, backlog_edit, code_brief
from nippo.review.chat import ChatSource
from nippo.review.compose import compose
from nippo.review.ledger import COUNTED, Ledger
from nippo.review.source import OpenReader, load_snapshot, read_project, save_snapshot
from nippo.sources import ICT, ISSUE_KEY, has_secret, redact

logger = logging.getLogger(__name__)
MAX_TEXT, MAX_BODY, MAX_OTHER = 500, 4000, 120
BRIEF_FIELD_LIMIT = 800


class RState(TypedDict, total=False):
    run_id: str
    project: str
    today: str
    scope: dict              # config.ProjectCfg as a dict, fixed for the run
    snapshot: str            # path of data/review/<run>/snapshot.json
    snapshot_hash: str
    comparison: dict
    activity: list[dict]
    activity_coverage: dict
    coverage: dict           # got / want / total / complete
    filters: dict
    analysis_revision: int
    findings: list[dict]
    actions: list[dict]
    due_windows: dict[str, list[str]]
    stats: dict
    facts_hash: str
    briefing: dict
    daily_summary: dict
    conversation: list[dict]
    message: dict            # the human's last words, waiting for `understand`: {text, blocked}
    intent: dict             # understood + checked by code
    pending: dict | None     # a Change waiting for "Đồng ý": resolved change, new filters, preview
    origin: str              # where answer / confirm return to: review
    selection: dict          # the 📤 press: {picked: [key], body, lang}; then accepted / rejected
    drafts: list[dict]       # runs made before the one-press flow only
    approvals: list[dict]
    audit: dict              # model / code / human
    route: str
    execution: dict  # timing and safe LangChain metadata for this checkpoint


@dataclass
class RDeps:
    """Per-run objects (runtime context, not checkpointed)."""

    root: Path
    open_reader: OpenReader
    brain: Any
    ledger: Ledger
    fallback: Any = field(default_factory=ScriptedBrain)
    chat: Callable[[str], ChatSource] | None = None  # project → chat.ChatSource for `investigate`; None = not connected
    now: Callable[[], float] = time.time
    snapshot_clock: Callable[[], datetime] = lambda: datetime.now(ICT)
    say: Callable[[str], None] = lambda _: None


def _stamp() -> str:
    return datetime.now(ICT).strftime("%H:%M:%S")


def _add(state: RState, kind: str, **entry: Any) -> dict:
    """audit with one more entry (a new dict: checkpoint values are never mutated in place)."""
    audit = {k: list(v) for k, v in (state.get("audit") or {"model": [], "code": [], "human": []}).items()}
    audit[kind].append({"at": _stamp(), **entry})
    return audit


def _say(state: RState, who: str, text: str, **extra: Any) -> list[dict]:
    return [*state.get("conversation", []), {"who": who, "text": text, "at": _stamp(), **extra}]


def _cfg(state: RState) -> config.ProjectCfg:
    return config.from_dict(state["scope"])


def _send_cfg(d: RDeps, state: RState) -> config.ProjectCfg:
    """The run's scope with the send limits of review.json as it is now: a later limit wins, as it does at send."""
    return replace(_cfg(state), limits=config.project(d.root, state["project"]).limits)


def _snap(state: RState) -> dict:
    return load_snapshot(state["snapshot"], state["snapshot_hash"])


def masker(snap: dict) -> rules.Masker:
    return rules.Masker(rules.people_of(snap))


def _history(d: RDeps, state: RState) -> list[dict]:
    cfg = _send_cfg(d, state)
    return d.ledger.history(state["project"], d.now() - max(cfg.limits.ticket_days, 1) * rules.DAY)


def _scan(d: RDeps, state: RState, snap: dict, filters: dict) -> tuple[list[dict], dict]:
    return rules.scan(snap, filters, _send_cfg(d, state), date.fromisoformat(state["today"]), _history(d, state), d.now(),
                      state["coverage"]["complete"])


# ---------- nodes ----------

def scope(state: RState, runtime: Runtime[RDeps]) -> RState:
    cfg = config.project(runtime.context.root, state["project"])
    return {"scope": cfg.as_dict(), "filters": rules.default_filters(cfg), "analysis_revision": 1, "conversation": [],
            "audit": _add({}, "code", node="scope", text=f"Cấu hình {cfg.key}: " + (
                "đã khai báo" if cfg.declared else "mặc định") + f", ngôn ngữ comment {cfg.lang}, "
                f"giới hạn {cfg.limits.text()}"),
            "origin": "review", "briefing": {}, "drafts": [],
            "approvals": [], "selection": {}, "pending": None}


def _read_project(state: RState, runtime: Runtime[RDeps]) -> RState:
    d = runtime.context

    async def go() -> dict:
        return await read_project(await d.open_reader(state["project"]), state["project"], d.say, d.snapshot_clock)
    snap = asyncio.run(go())
    path, sha = save_snapshot(d.root, state["run_id"], snap)
    got, want = len(snap["issues"]), snap["total_open"]
    cov = {"got": got, "want": want, "total": snap["total_all"], "complete": got >= want,
           "other": snap.get("other_status", 0)}
    text = (f"Đọc {got}/{want} ticket chưa đóng ({snap['total_all']} ticket cả dự án) bằng tool đọc; lưu snapshot "
            f"sha256 {sha[:12]}… Không lưu mô tả và comment." + ("" if cov["complete"] else " CHƯA ĐỦ → khóa phần nhắc.")
            + (f" Gồm {cov['other']} ticket ở trạng thái tùy chỉnh." if cov["other"] else ""))
    return {"today": datetime.fromisoformat(snap["fetched_at"]).astimezone(ICT).date().isoformat(),
            "snapshot": path, "snapshot_hash": sha, "coverage": cov,
            "activity": snap.get("activity", []), "activity_coverage": snap.get("activity_coverage", {}),
            "audit": _add(state, "code", node="fetch", text=text)}


def scan(state: RState, runtime: Runtime[RDeps]) -> RState:
    snap = _snap(state)
    rows, stats = _scan(runtime.context, state, snap, state["filters"])
    cfg, today = _cfg(state), date.fromisoformat(state["today"])
    actions = rules.next_actions(snap["issues"], cfg, state["filters"], today)
    windows = rules.due_windows(snap["issues"], cfg, state["filters"], today)
    fh = rules.facts_hash(rows, stats)
    same = fh == (state.get("briefing") or {}).get("facts_hash")
    return {"actions": actions, "due_windows": windows, "findings": rows, "stats": stats,
            "facts_hash": fh, "route": "review" if same else "brief",
            "audit": _add(state, "code", node="scan", text=f"{stats['findings']} vấn đề trên {stats['tickets']} ticket "
                          f"(trong phạm vi {stats['in_scope']}); nhắc được {stats['nudgeable']}; "
                          + ("dữ kiện không đổi → không gọi model tóm tắt lại" if same else "dữ kiện mới → tóm tắt"))}


def _brief_input(state: RState, snap: dict, m: rules.Masker) -> tuple[str, dict]:
    rows, st = state["findings"], state["stats"]

    def masked(value: str) -> str:
        return m.mask(value, strict=True)[0][:BRIEF_FIELD_LIMIT]

    def line(it: dict) -> str:
        est = "—" if it["estimate"] is None else f'{it["estimate"]:g}h'
        return (f'{it["key"]} | {masked(it["title"])} | {masked(it["type"])} | {masked(it["status"])} | '
                f'{m.code.get(it["assignee_id"], "unassigned")} | start {it["start"] or "—"} | due {it["due"] or "—"} | '
                f'est {est} | ms {masked(it["milestone"]) or "—"}')
    keys = {r["key"] for r in rows}
    others = [it for it in snap["issues"] if it["key"] not in keys and rules.in_scope(it, state["filters"])]
    text = "\n".join([
        f'Project {state["project"]} · today {state["today"]} · not closed: {st["open"]} (read {state["coverage"]["got"]}/'
        f'{state["coverage"]["want"]}) · in review scope: {st["in_scope"]}',
        ("Rules: overdue = due date passed and still open; no_start / no_due / no_estimate = field empty (0h is an "
         "estimate), checked only once a ticket is past Open (an Open ticket may still lack them)."),
        f'Findings: {st["findings"]} on {st["tickets"]} tickets; by rule {json.dumps(st["by_rule"])}',
        "Tickets with findings (key | title | type | status | person | start | due | estimate | milestone | flags):",
        *(line(r) + f' | flags {",".join(r["flags"])}' for r in rows),
        f"Other tickets in scope ({len(others)}, first {MAX_OTHER}):", *(line(i) for i in others[:MAX_OTHER])])
    data = {"findings": [{"key": r["key"], "flags": r["flags"], "who": m.label(r["assignee_id"]),
                          "late": r["detail"].get("days_late", 0)} for r in rows]}
    return text, data


def _bare(text: str, project: str) -> str:
    """Text without ticket keys, person codes and the project key: what is left must hold no digits."""
    return rules.P_CODE.sub("", ISSUE_KEY.sub("", text)).replace(project, "")


def _check_brief(b: Any, keys: set[str], project: str = "") -> tuple[dict, list[str]]:
    """Keep points that cite known tickets and carry no numbers of their own (the page renders numbers)."""
    kept, dropped = [], []
    def strange(text: str) -> bool:  # a key written into the text must be a ticket of the snapshot too (it becomes a link)
        return any(k not in keys for k in ISSUE_KEY.findall(text))
    for p in b.points[:3]:  # the page shows at most three: the rest is in the table
        bare = _bare(p.text_vi, project)
        if any(k not in keys for k in p.keys) or strange(p.text_vi) or any(ch.isdigit() for ch in bare):
            dropped.append(p.text_vi)
        else:
            kept.append({"text_vi": p.text_vi, "keys": [k for k in p.keys if k in keys]})
    heads = {}
    for k, v in (("headline_vi", b.headline_vi), ("headline_ja", b.headline_ja)):
        numbered = any(ch.isdigit() for ch in _bare(v, project)) or strange(v)
        heads[k] = "" if numbered else v
        if numbered:
            dropped.append(v)
    return {**heads, "points": kept}, dropped


def brief(state: RState, runtime: Runtime[RDeps]) -> RState:
    d, snap = runtime.context, _snap(state)
    m = masker(snap)
    text, data = _brief_input(state, snap, m)
    via = getattr(d.brain, "via", "model")
    try:
        out = d.brain.brief(text, data)
    except Exception as exc:  # noqa: BLE001 - any model failure: the code summary still works
        logger.warning("brief: model failed: %s", type(exc).__name__)
        out, via = code_brief(data), f"code (model lỗi: {type(exc).__name__})"
    keys = {it["key"] for it in snap["issues"]}
    checked, dropped = _check_brief(out, keys, state["project"])
    if not checked["points"]:
        checked, _ = _check_brief(code_brief(data), keys, state["project"])
        via += " → code (không còn ý nào hợp lệ)"
    activity.record(via=via, kept=len(checked["points"]), dropped=len(dropped))
    audit = _add(state, "model", node="brief", via=via, input=f"{len(text.splitlines())} dòng: findings + ticket trong phạm vi "
                 "(tên người đã che thành P1/P2…, không có mô tả/comment)", output=out.model_dump())
    audit = _add({"audit": audit}, "code", node="brief", text=f"Kiểm tóm tắt: giữ {len(checked['points'])} ý, bỏ {len(dropped)}"
                 + (f" (có chữ số hoặc key lạ: {'; '.join(dropped)[:300]})" if dropped else ""))
    return {"briefing": {**checked, "via": via, "facts_hash": state["facts_hash"]}, "audit": audit}


def review(state: RState) -> RState:
    """⏸ The findings table with one pre-filled comment per ticket, and the chat. Nothing before interrupt(): this node
    re-runs from the top on resume. 📤 on one ticket → {type: send, key, body}: the human approved exactly that text."""
    dec = interrupt({"stage": "review", "revision": state["analysis_revision"]})
    kind = dec.get("type") if isinstance(dec, dict) else None
    if kind == "daily_summary" and isinstance(dec.get("window"), str) and dec["window"] in daily.WINDOWS:
        return {"route": "answer", "intent": {"kind": kind, "window": dec["window"]},
                "audit": _add(state, "human", node="review", text=f"Tóm tắt ngày · {daily.WINDOWS[dec['window']]}")}
    if kind == "send":
        key = dec.get("key") if isinstance(dec.get("key"), str) and ISSUE_KEY.fullmatch(dec.get("key")) else ""
        body = dec.get("body") if isinstance(dec.get("body"), str) else ""
        lang = dec.get("lang") if dec.get("lang") in config.LANGS else ""
        return {"route": "validate", "selection": {"picked": [key] if key else [], "body": body, "lang": lang},
                "audit": _add(state, "human", node="review", text=f"📤 Gửi comment vào {key or '(key không hợp lệ)'}")}
    text, blocked = said(dec) if kind == "say" else ("", "")
    return {"route": "understand", "message": {"text": text, "blocked": blocked}, "origin": "review",
            "conversation": _say(state, "human", text) if text else state.get("conversation", []),
            "audit": _add(state, "human", node="review", text=f"Nói: {text}" if text else f"Quyết định không đọc được: {kind}")}


SECRET_SAID = "[đã che: tin nhắn có thông tin đăng nhập]"


def said(dec: dict) -> tuple[str, str]:
    """(text kept in the state, why it is blocked). A credential is never kept, not even in the conversation; a message
    over MAX_TEXT is refused whole rather than cut (its end may undo its start: "… nhưng đừng đổi gì")."""
    text = str(dec.get("text", "")).strip()
    if dec.get("blocked") == "secret" or has_secret(text):
        return SECRET_SAID, "secret"
    if len(text) > MAX_TEXT:
        return text[:MAX_TEXT - 1] + "…", f"long:{len(text)}"
    return text, ""


def _match(names: list[str], known: list[str]) -> tuple[list[str], list[str]]:
    """Exact names from case-insensitive input; (matched, unknown)."""
    low = {k.lower(): k for k in known}
    ok = [low[n.lower()] for n in names if n.lower() in low]
    return ok, [n for n in names if n.lower() not in low]


def _resolve(it: Intent, state: RState, snap: dict, m: rules.Masker, masked: str = "") -> tuple[dict, list[str]]:
    """Code checks every reference the model made; anything unknown becomes a question back to the human."""
    out: dict[str, Any] = {"kind": it.kind, "understood_vi": m.unmask(it.understood_vi), "question_vi": m.unmask(it.question_vi),
                           "question_ja": m.unmask(getattr(it, "question_ja", "") or "")}
    problems: list[str] = []
    keys = {i["key"] for i in snap["issues"]}

    def person(code: str | None) -> int | None:
        if code and code not in m.by_code:
            problems.append(f"không có người {code}")
        return m.by_code.get(code or "")
    if it.kind == "query" and it.query is None or it.kind == "change" and it.change is None:
        problems.append("model không nêu rõ câu hỏi hay thay đổi")
    elif it.kind == "query" and it.query:
        q = it.query.model_dump()
        q["person_id"] = person(q.pop("person"))
        typed = [w.strip() for w in q.get("title_words") or [] if w.strip()]
        words = [w for w in typed if 2 <= len(w) <= 40]
        q["title_words"] = list(dict.fromkeys(words))[:8]
        if q["type"] == "search" and not q["title_words"]:
            problems.append("chưa rõ cần tìm ticket về chủ đề gì")
        if q["type"] == "investigate" and not q["title_words"] and not q.get("key"):
            problems.append("chưa rõ cần tìm hiểu chuyện gì (tên chức năng, lỗi hoặc mã ticket)")
        elif len(words) < len(typed):  # a condition is refused, not dropped: dropping it would widen the answer
            problems.append("từ khóa quá ngắn hoặc quá dài: " + ", ".join(f"“{w[:40]}”" for w in typed if w not in words))
        if q["type"] == "investigate":  # a closed ticket is fine here: only its key is searched
            named = [q["key"]] if q.get("key") else []
            named += ISSUE_KEY.findall(" ".join(q["title_words"]).upper())  # a key hidden in the search words too
            for k in dict.fromkeys(named):
                if not ISSUE_KEY.fullmatch(k) or k.rsplit("-", 1)[0] != state["project"]:
                    problems.append(f"{k} không phải mã ticket của dự án {state['project']}")
        elif (q["type"] == "explain_ticket" or q.get("key")) and q.get("key") not in keys:
            problems.append(f"không thấy ticket {q.get('key')} trong các ticket chưa đóng")
        out["query"] = q
    elif it.kind == "change" and it.change:
        ch, cfg = it.change, _cfg(state)
        statuses, bad_s = _match(ch.active_statuses, sorted({*snap["statuses"], *cfg.active_statuses}))
        types, bad_t = _match(ch.exclude_types, snap["types"])
        problems += [f"không có trạng thái “{s}”" for s in bad_s] + [f"không có loại ticket “{t}”" for t in bad_t]
        problems += [f"không thấy ticket {k}" for k in ch.exclude_keys if k not in keys]
        res = {"exclude_people": [p for p in (person(c) for c in ch.exclude_people) if p is not None],
               "include_people": [p for p in (person(c) for c in ch.include_people) if p is not None],
               "exclude_keys": [k for k in ch.exclude_keys if k in keys], "exclude_types": types,
               "active_statuses": statuses, "enabled_rules": list(ch.enabled_rules), "group_by": ch.group_by,
               "reset": ch.reset}
        both = sorted(set(res["exclude_people"]) & set(res["include_people"]))
        problems += [f"vừa bỏ qua vừa tính lại {m.code[p]}" for p in both]
        for group in re.findall(r"\((P\d+(?:/P\d+)+)\)", masked):  # one typed name, several people: which one?
            codes = group.split("/")
            if {*ch.exclude_people, *ch.include_people} & set(codes):
                problems.append("tên bạn gõ khớp nhiều người: " + " hay ".join(codes))
        if not problems and not any(res.values()):
            problems.append("không thấy điều gì cần đổi")
        out["change"] = res
    elif it.kind == "tone":
        problems.append("agent không viết lại comment: bạn sửa thẳng trong ô comment của ticket rồi bấm 📤")
    if problems:
        out["kind"], out["question_vi"] = "clarify", "Agent chưa làm được vì " + "; ".join(problems) + ". Bạn nói rõ hơn giúp?"
    return out, problems


def describe(ch: dict, m: rules.Masker) -> str:
    """A resolved Change in words, with every name the code matched."""
    parts = []
    if ch.get("reset"):
        parts.append("về bộ lọc mặc định")
    if ch.get("exclude_people"):
        parts.append("bỏ qua " + ", ".join(f"{m.label(p)} ({m.code[p]})" for p in ch["exclude_people"]))
    if ch.get("include_people"):
        parts.append("tính lại " + ", ".join(f"{m.label(p)} ({m.code[p]})" for p in ch["include_people"]))
    if ch.get("exclude_keys"):
        parts.append("bỏ ticket " + ", ".join(ch["exclude_keys"]))
    if ch.get("exclude_types"):
        parts.append("bỏ loại " + ", ".join(ch["exclude_types"]))
    if ch.get("active_statuses"):
        parts.append("chỉ trạng thái " + ", ".join(ch["active_statuses"]))
    if ch.get("enabled_rules"):
        parts.append("chỉ luật " + ", ".join(rules.RULES[r][0] for r in ch["enabled_rules"]))
    if ch.get("group_by"):
        parts.append("gom theo " + ("người" if ch["group_by"] == "person" else "ticket"))
    return " · ".join(parts)


def _context(state: RState, snap: dict, m: rules.Masker) -> str:
    rows, f = state.get("findings", []), state["filters"]
    per = {}
    for r in rows:
        if r["assignee_id"] is not None:
            per[m.code[r["assignee_id"]]] = per.get(m.code[r["assignee_id"]], 0) + 1
    def said(c: dict) -> str:  # an investigate answer quotes Google Chat: it never goes back into the next prompt
        if ((c.get("intent") or {}).get("query") or {}).get("type") == "investigate":
            return "[đã trả lời bằng tin Google Chat: không đưa lại cho model]"
        return redact(m.mask(c["text"])[0])[:200]
    conv = [f'{c["who"]}: {said(c)}' for c in state.get("conversation", [])[-7:-1]]
    return "\n".join([
        f'Stage: {state.get("origin", "review")}',
        "People: " + ", ".join(f"{c} ({per.get(c, 0)} tickets with findings)" for c in m.by_code),
        "Statuses: " + ", ".join(snap["statuses"]), "Issue types: " + ", ".join(snap["types"]),
        "Current filters: excluded people " + (", ".join(m.code[p] for p in f["exclude_people"] if p in m.code) or "none")
        + f'; statuses {", ".join(f["active_statuses"])}; excluded types {", ".join(f["exclude_types"]) or "none"}; '
        f'rules {", ".join(f["enabled_rules"])}; group by {f["group_by"]}',
        "Tickets with findings: " + (", ".join(r["key"] for r in rows) or "none"),
        "Recent conversation:", *conv])


def understand(state: RState, runtime: Runtime[RDeps]) -> RState:
    d, snap = runtime.context, _snap(state)
    m, text, blocked = masker(snap), state["message"]["text"], state["message"].get("blocked", "")
    masked, hits = m.mask(text)
    if not text:
        intent, via = Intent(kind="unsupported", understood_vi="Tin nhắn trống."), "code"
    elif blocked == "secret" or has_secret(text):  # credentials typed into the chat never go to a model, nor are kept
        intent, via = Intent(kind="unsupported", understood_vi="Tin nhắn có thông tin đăng nhập (mật khẩu, token, "
                             "Authorization…): agent đã che, không lưu và không gửi cho model. Đừng dán thông tin đăng nhập vào đây."), "code"
        masked, hits = "[đã che]", {}
    elif blocked.startswith("long:"):
        intent, via = Intent(kind="unsupported", understood_vi=f"Tin nhắn dài {blocked[5:]} ký tự, quá {MAX_TEXT}: agent không "
                             "đọc một phần (phần cuối có thể đổi nghĩa phần đầu). Bạn rút gọn rồi gửi lại."), "code"
        masked, hits = f"[không đọc: {blocked[5:]} ký tự]", {}
    elif edit := backlog_edit(text):
        intent, via = edit, "code"
    else:
        ctx = _context(state, snap, m)
        try:
            intent, via = d.brain.understand(ctx, masked), getattr(d.brain, "via", "model")
        except Exception as exc:  # noqa: BLE001 - model down / bad output: the scripted reader still answers
            logger.warning("understand: model failed: %s", type(exc).__name__)  # the text may echo the prompt
            intent, via = d.fallback.understand(ctx, masked), f"kịch bản (model lỗi: {type(exc).__name__})"
    res, problems = _resolve(intent, state, snap, m, masked)
    res |= {"via": via, "masked": masked, "names": hits}
    upd: RState = {"intent": res, "audit": _add(state, "model", node="understand", via=via, input=masked,
                                                output=intent.model_dump(exclude_none=True))}
    note = ("Tên đã che: " + ", ".join(f"{k}→{v}" for k, v in res["names"].items()) + ". ") if res["names"] else ""
    new_f = None
    if res["kind"] == "change":
        new_f = rules.apply_change(state["filters"], res["change"], rules.default_filters(_cfg(state)))
        if new_f == state["filters"]:  # nothing would change: say so, no confirm, no new revision
            res |= {"kind": "noop", "understood_vi": f'Phạm vi review đã như vậy rồi ({describe(res["change"], m)}): '
                                                     "không có gì để đổi."}
    note += ("Kiểm: " + "; ".join(problems) + " → hỏi lại, không đổi gì" if problems
             else "Kiểm: chặn trước model, không gọi model" if via == "code"
             else "Kiểm: không đổi gì vì bộ lọc đã như vậy" if res["kind"] == "noop"
             else "Kiểm: model nói không làm được" if res["kind"] in ("unsupported", "clarify")
             else "Kiểm: mọi tên/key/trạng thái model nêu đều có thật"
             + (f" (model lỗi → kịch bản: {via})" if via.startswith("kịch bản (") else ""))
    if res["kind"] == "change" and new_f is not None:
        new_rows, new_stats = _scan(d, state, snap, new_f)
        p = rules.preview(state["findings"], new_rows)
        old_stats = state.get("stats") or {}
        p["counts"] = [(k, old_stats.get(k), new_stats.get(k)) for k in ("in_scope", "tickets", "findings")]
        upd["pending"] = {"change": res["change"], "filters": new_f, "preview": p, "text": rules.preview_text(p),
                          "describe": describe(res["change"], m)}
        note += f" · xem trước: {upd['pending']['text']}"
        upd["route"] = "confirm"
    else:
        upd["route"] = "answer"
    activity.record(via=via, intent=res["kind"], query=(res.get("query") or {}).get("type"))
    upd["audit"] = _add({"audit": upd["audit"]}, "code", node="understand", text=note)
    return upd


def _daily_answer(state: RState, snap: dict, d: RDeps, window: str) -> dict:
    """Reserve outside the checkpoint before calling even a fallible provider."""
    run, actions = state["run_id"], state.get("actions", [])
    names = masker(snap)
    payload = daily.summary_input(snap, window, actions, names)
    digest = daily.summary_hash(payload)
    result = {"window": window, "hash": digest, "source": "template", "lines": daily.template_summary(payload)}
    if not payload["facts"]:
        return result
    if not d.ledger.reserve_summary(run):
        cached = d.ledger.cached_summary(run) or {}
        return cached if cached.get("hash") == digest else result
    try:
        lines = daily.validate_summary(d.brain.daily_summary(payload), payload, daily.summary_masker(snap, names))
        if lines:
            result.update(source="ai", lines=lines)
    except Exception as exc:  # noqa: BLE001 - invalid output and provider errors spend the same attempt
        logger.warning("Daily summary unavailable (%s)", type(exc).__name__)
    d.ledger.save_summary(run, result)
    return result


def answer(state: RState, runtime: Runtime[RDeps]) -> RState:
    it, snap = state["intent"], _snap(state)
    if it["kind"] == "daily_summary":
        summary = _daily_answer(state, snap, runtime.context, it["window"])
        return {"route": "review", "daily_summary": summary}
    m = masker(snap)
    ja = is_japanese((state.get("message") or {}).get("text", ""))  # asked in Japanese → answered in Japanese
    if it["kind"] == "query" and it["query"]["type"] == "investigate":
        d = runtime.context
        d.say("Đang tìm trong ticket và Google Chat…")
        chat = d.chat(state["project"]) if d.chat else None
        text, note = investigate.run(chat, d.brain, d.fallback, it["query"], snap, state["message"]["text"])
        activity.record(via=note.get("via"), calls=note["calls"], messages=note.get("messages", 0),
                        dropped=note.get("dropped_claims", 0))
        return {"conversation": _say(state, "agent", text, intent=it), "route": state.get("origin", "review"),
                "audit": _add(state, "code", node="answer", text=(
                    f'investigate: từ khóa {", ".join(note["terms"]) or "-"}; {note["calls"]} lượt gọi chat'
                    + (f' (+{note.get("reused", 0)} dùng lại)' if note.get("reused") else "")
                    + (f'; dừng: {note["stopped"]}' if note["stopped"] else "")
                    + f'; {len(note.get("threads", []))} thread, {note.get("messages", 0)} tin đưa model ({note.get("via") or "không gọi model"})'
                    + (f'; bỏ {note["dropped_claims"]} ý không có dẫn chứng' if note.get("dropped_claims") else "")))}
    if it["kind"] == "query":
        say = answer_ja if ja else rules.answer
        text = say(it["query"], state["findings"], snap, state["filters"], date.fromisoformat(state["today"]), m)
    elif it["kind"] == "clarify":
        text = (it.get("question_ja") or JA_FALLBACK) if ja else (it["question_vi"] or "Bạn nói rõ hơn giúp?")
    elif it["kind"] == "noop":
        text = JA_NOOP if ja else it["understood_vi"]
    elif it.get("via") == "code":  # blocked by code before any model: the reason is the whole answer
        text = it["understood_vi"]
    elif ja:
        text = JA_UNSUPPORTED
    else:
        text = ((it["understood_vi"] + " ") if it["understood_vi"] else "") + (
            "Agent làm được: trả lời câu hỏi về kết quả, đổi phạm vi review. "
            "Comment: sửa thẳng trong ô của ticket rồi bấm 📤 (agent không tự gửi).")
    return {"conversation": _say(state, "agent", text, intent=it), "route": state.get("origin", "review")}


def confirm(state: RState) -> RState:
    """⏸ Show the code-computed diff; apply only on "Đồng ý"."""
    dec = interrupt({"stage": "confirm", "revision": state["analysis_revision"]})
    yes = isinstance(dec, dict) and dec.get("type") == "yes"
    audit = _add(state, "human", node="confirm", text=("Đồng ý: " if yes else "Không: ") + state["pending"]["describe"])
    if yes:
        return {"route": "apply_change", "audit": audit, "conversation": _say(state, "human", "Đồng ý")}
    conv = _say({"conversation": _say(state, "human", "Không")}, "agent", "Đã bỏ thay đổi; giữ nguyên như trước.")
    return {"route": state.get("origin", "review"), "pending": None, "audit": audit, "conversation": conv}


def apply_change(state: RState) -> RState:
    p, f = state["pending"], state["pending"]["filters"]
    return {"filters": f, "analysis_revision": state["analysis_revision"] + 1, "pending": None, "origin": "review",
            "selection": {}, "route": "scan",
            "conversation": _say(state, "agent", f'Đã áp dụng: {p["describe"]} ({p["text"]}).'),
            "audit": _add(state, "code", node="apply_change", text=f'Bộ lọc mới, revision {state["analysis_revision"] + 1}: {p["describe"]}')}


def validate(state: RState, runtime: Runtime[RDeps]) -> RState:
    """The 📤 press, checked by code: the ticket may still be reminded (assignee, cooldown, 24 h limits, not already sent
    in this run) and the comment text is not empty. Rejected → back to `review` with the reason in the chat."""
    from nippo.delivery import body_problem

    d, sel = runtime.context, state.get("selection") or {}
    picked, body = sel.get("picked") or [], clean_text(sel.get("body") or "")[:MAX_BODY]
    acc, rej = rules.validate(picked, state["findings"], _history(d, state), _send_cfg(d, state), d.now())
    done = {a["key"] for a in state.get("approvals", [])
            if d.ledger.get(a["approval_id"]).get("state") in COUNTED}
    why = ("đã gửi trong lượt này" if acc and acc[0] in done else
           "comment đang trống" if acc and not body else body_problem(body) if acc else "")
    if why:
        acc, rej = [], [{"key": picked[0], "reason": why}]
    text = (f"Hợp lệ: {acc[0]}." if acc else
            "Không gửi: " + "; ".join(f'{r["key"]}: {r["reason"]}' for r in rej) + "." if rej else "Không gửi: chưa chọn ticket.")
    return {"selection": {**sel, "body": body, "accepted": acc, "rejected": rej}, "route": "record" if acc else "review",
            "conversation": state.get("conversation", []) if acc else _say(state, "agent", text),
            "audit": _add(state, "code", node="validate", text=text)}


def digest(rec: dict) -> str:
    keys = ("approval_id", "run_id", "project", "key", "assignee_id", "body", "facts")
    return hashlib.sha256(json.dumps({k: rec[k] for k in keys}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def record(state: RState) -> RState:
    """An immutable approval of exactly the text the human sent. The id comes from run + decision count + key, so re-running
    this node changes nothing. Back to `review`: the server sends this one approval after the checkpoint is written."""
    sel, cfg = state.get("selection") or {}, _cfg(state)
    key = (sel.get("accepted") or [""])[0]
    row = next((r for r in state["findings"] if r["key"] == key), None)
    if row is None:
        return {"route": "review"}
    n = len(state["audit"]["human"])
    aid = hashlib.sha256(f'{state["run_id"]}|{n}|{key}'.encode()).hexdigest()[:16]
    if any(a["approval_id"] == aid for a in state.get("approvals", [])):
        return {"route": "review"}
    body = sel["body"]
    lang = sel.get("lang") if sel.get("lang") in config.LANGS else cfg.lang  # the VI/JA switch on the comment box
    rec = {"approval_id": aid, "run_id": state["run_id"], "project": state["project"], "key": key,
           "assignee_id": row["assignee_id"], "assignee": row["assignee"], "lang": lang,
           "tone": "standard" if body == compose(row, "standard", lang) else "edited",
           "body": body, "facts": rules.facts(row), "snapshot_hash": state["snapshot_hash"],
           "analysis_revision": state["analysis_revision"], "approved_at": datetime.now(ICT).isoformat(timespec="seconds")}
    text = f"Đã ghi bản duyệt {key} ({'mẫu' if rec['tone'] == 'standard' else 'đã sửa tay'}); đang gửi."
    return {"approvals": [*state.get("approvals", []), {**rec, "sha": digest(rec)}], "route": "review",
            "selection": {}, "audit": _add(state, "code", node="record", text=text)}


# ---------- graph ----------

def _router(allowed: list[str], default: str) -> Callable[[RState], str]:
    return lambda s: s.get("route") if s.get("route") in allowed else default


ROUTES = {
    "scan": (["brief", "review"], "review"),
    "review": (["understand", "answer", "validate"], "understand"),
    "understand": (["answer", "confirm"], "answer"),
    "answer": (["review"], "review"),
    "confirm": (["apply_change", "review"], "review"),
    "validate": (["record", "review"], "review"),
}
EDGE_LABELS = {
    ("scan", "brief"): "dữ kiện đổi", ("scan", "review"): "chỉ gom lại", ("review", "understand"): "nói",
    ("review", "answer"): "tóm tắt ngày",
    ("review", "validate"): "📤 gửi", ("understand", "answer"): "hỏi", ("understand", "confirm"): "đổi phạm vi",
    ("answer", "review"): "về review", ("confirm", "apply_change"): "đồng ý", ("confirm", "review"): "Giữ",
    ("validate", "record"): "hợp lệ", ("validate", "review"): "Bị chặn", ("record", "review"): "đã ghi",
}
NODE_HELP = {
    "__start__": "Một lượt review: thread riêng project-review:<run> trong .checkpoints/review.sqlite.",
    "scope": "Code đọc review.json (tùy chọn): ngôn ngữ comment, ticket được gửi, giới hạn gửi; không khai báo → mặc định.",
    "fetch": "Code đọc mọi ticket chưa đóng qua M-HUB (chỉ tool đọc), lưu snapshot + hash, tính độ phủ. Không lưu mô tả, comment.",
    "compare": "Code so với lượt trước cùng dự án đã đọc đủ ticket, cố định mốc cho các nhánh.",
    "scan": "Code tìm vấn đề: trễ hạn, thiếu ngày bắt đầu / hạn / estimate (0 giờ vẫn là có); ai nhắc được (cooldown, giới hạn).",
    "brief": "Model viết tóm tắt (structured output Brief) từ dữ kiện đã che tên. Code bỏ ý có chữ số hoặc key lạ; model lỗi → tóm tắt bằng code.",
    "review": "⏸ Dừng chờ người: bảng vấn đề, mỗi ticket nhắc được có ô comment soạn sẵn + nút 📤, và khung chat. Tóm tắt ngày → answer. Nói → understand; 📤 → validate.",
    "understand": "Model hiểu lời người thành đúng 1 Intent (structured output). Code kiểm mọi tên/key/trạng thái; mơ hồ → hỏi lại.",
    "answer": "Tóm tắt ngày theo yêu cầu, kiểm tra dẫn chứng, tối đa một lần gọi model mỗi lượt review. "
              "Code trả lời câu hỏi (giải thích ticket, xếp hạng người, đếm, liệt kê, tìm theo chủ đề) trên snapshot. "
              "“Tại sao…”: code tìm Google Chat (chỉ đọc, tối đa 6 lượt), model tóm tắt 1 lần, code kiểm trích dẫn. Về chỗ cũ.",
    "confirm": "⏸ Thẻ xác nhận: thay đổi đã hiểu và số vấn đề/ticket thay đổi (code tính trước). Đồng ý → apply_change.",
    "apply_change": "Code đổi bộ lọc, tăng revision, bỏ bản nháp của ticket bị loại, rồi quét lại.",
    "validate": "Python kiểm tra người phụ trách, thời gian giữa hai lần nhắc, hạn mức 24 giờ, lịch sử gửi và nội dung comment.",
    "record": "Code ghi bản duyệt bất biến đúng nội dung bạn gửi (id cố định, hash, giá trị trường lúc duyệt), rồi về review. Server gửi bản này ngoài đồ thị.",
}


def build_graph(checkpointer: Any = None) -> Any:
    def fetch(state: RState, runtime: Runtime[RDeps]) -> RState:
        # Replaying before fetch must not overwrite this thread's immutable snapshot.
        if checkpointer is not None:
            for cp in checkpointer.list(thread(state["run_id"])):
                v = cp.checkpoint["channel_values"]
                if v.get("snapshot") and v.get("project") == state["project"]:
                    _snap(v)
                    fields = ("today", "snapshot", "snapshot_hash", "coverage", "activity", "activity_coverage")
                    return {**{k: v[k] for k in fields if k in v},
                            "audit": _add(state, "code", node="fetch", text="Dùng lại snapshot của lượt này.")}
        return _read_project(state, runtime)

    def compare(state: RState) -> RState:
        return {"comparison": delta.compare(checkpointer, state, _snap(state))}

    g = StateGraph(RState, context_schema=RDeps)
    for name, fn in [("scope", scope), ("fetch", fetch), ("compare", compare), ("scan", scan), ("brief", brief), ("review", review),
                     ("understand", understand), ("answer", answer), ("confirm", confirm), ("apply_change", apply_change),
                     ("validate", validate), ("record", record)]:
        g.add_node(name, activity.measured(fn))
    g.add_edge(START, "scope")
    g.add_edge("scope", "fetch")
    g.add_edge("fetch", "compare")
    g.add_edge("compare", "scan")
    g.add_edge("brief", "review")
    g.add_edge("apply_change", "scan")
    g.add_edge("record", "review")
    for node, (allowed, default) in ROUTES.items():
        g.add_conditional_edges(node, _router(allowed, default), allowed)
    return g.compile(checkpointer=checkpointer)


def open_checkpointer(root: Path) -> SqliteSaver:
    folder = root / ".checkpoints"
    folder.mkdir(exist_ok=True)
    saver = SqliteSaver(sqlite3.connect(folder / "review.sqlite", check_same_thread=False))
    saver.setup()  # tables now: the page lists runs before the first run writes anything
    return saver


def thread(run_id: str) -> dict:
    return {"configurable": {"thread_id": f"project-review:{run_id}"}}
