"""Report schema plus the deterministic Python half: evidence check, carry-over, render, diff."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from nippo.sources import DayCache

Status = Literal["Done", "Đang làm", "Chưa đủ bằng chứng"]
FLAG_DAYS = 3
MAX_QUOTE = 200
MANUAL = {"summary_vi": "Agent chưa có bằng chứng kiểm chứng được cho việc này.",
          "summary_ja": "本件は検証可能な根拠を確認できておりません。",
          "next_action_vi": "Kiểm tra thủ công.", "next_action_ja": "手動で確認いたします。"}
STATUS_JA = {"Done": "完了", "Đang làm": "対応中", "Chưa đủ bằng chứng": "根拠不足"}
REJECTED, SKIPPED = "loại trích dẫn", "model bỏ sót"  # verify() note markers; the graph retries on these
# Next-action kinds, most urgent first. Python picks the kind; the model only writes next_action_* detail.
ACTIONS = {"follow_up": ("Nhắc", "催促"), "escalate": ("Báo PM", "PMへ相談"), "verify": ("Kiểm tra", "要確認"),
           "continue": ("Tiếp tục", "継続"), "close": ("Đóng", "完了")}
CLOSED = ("Resolved", "Closed")


def _specific(ev: dict) -> bool:
    """A chat message or Backlog comment. A bare issue key only proves summary/status/due, not a story."""
    return ev.get("source") == "chat" or "#" in ev.get("id", "")


class Evidence(BaseModel):
    source: Literal["chat", "backlog"]
    id: str = Field(description="Exact id from a tool result: chat message id, Backlog comment id (KEY#c123) or issue key")
    quote: str = Field(description="Verbatim substring copied from that record, at most 200 characters")


class ReportItem(BaseModel):
    task_id: str
    status: Status
    evidence: list[Evidence]
    blocker: str = Field(description="Vietnamese: who or what the task is waiting for; empty string if nothing")
    blocker_ja: str = Field(description="Same as blocker in polite Japanese; empty string if nothing")
    summary_vi: str
    summary_ja: str = Field(description="Polite business Japanese (敬語)")
    next_action_vi: str
    next_action_ja: str


class DailyReport(BaseModel):
    report_date: str
    items: list[ReportItem]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\\n", " ")).strip().lower()  # quotes copied from JSON may keep \n


def evidence_fields(cache: DayCache, ev: Evidence) -> list[str] | None:
    """The exact text fields a tool returned for this id, or None if the id does not exist."""
    if ev.source == "chat":
        return next(([m["text"]] for m in cache.chat if m["id"] == ev.id), None)
    key, sep, _ = ev.id.partition("#")
    issue = cache.issues.get(key)
    if issue is None:
        return None
    if not sep:
        return [issue["summary"], issue["status"], issue["due"]]
    c = next((c for c in issue["comments"] if c["id"] == ev.id), None)
    return None if c is None else [c["text"], *c["changes"]]


def _check(ev: Evidence, task_id: str, cache: DayCache, seen: dict[str, set[str]] | None,
           plan_ids: set[str]) -> str | None:
    """Return why a citation is rejected, or None if it holds."""
    q = _norm(ev.quote)
    if not q or len(ev.quote) > MAX_QUOTE:
        return "trích dẫn rỗng hoặc quá dài"
    if ev.source == "backlog" and ev.id.partition("#")[0] != task_id:
        return "trích Backlog của issue khác"
    if seen is not None and ev.id.partition("#")[0] not in seen.get(task_id, set()) and ev.id not in seen.get(task_id, set()):
        return "agent không lấy bản ghi này cho việc này"
    if ev.source == "chat":
        msg = next((m for m in cache.chat if m["id"] == ev.id), None)
        others = cache.thread_keys(msg["thread"]) & (plan_ids - {task_id}) if msg else set()
        if others and task_id not in cache.thread_keys(msg["thread"]):
            return f"tin thuộc thread của {', '.join(sorted(others))}"
    fields = evidence_fields(cache, ev)
    if fields is None:
        return "id không tồn tại"
    if not any(q in _norm(f) for f in fields):
        return "câu trích không có trong bản ghi"
    return None


def verify(report: DailyReport, cache: DayCache, plan: dict,
           seen: dict[str, set[str]] | None = None) -> tuple[list[dict], list[str]]:
    """Drop fabricated or cross-task evidence, downgrade unsupported claims, add tasks the model skipped.

    `seen` maps task_id -> record ids the tools returned for that task (None skips this check).
    """
    notes: list[str] = []
    by_id = {it.task_id: it for it in report.items}
    plan_ids = {t["id"] for t in plan["tasks"]}
    rows = []
    for task in plan["tasks"]:
        item = by_id.get(task["id"])
        if item is None:
            notes.append(f'{task["id"]}: {SKIPPED}, gán "Chưa đủ bằng chứng"')
            rows.append({"task": task, "status": "Chưa đủ bằng chứng", "evidence": [], "blocker": "",
                         "blocker_ja": "", **MANUAL})
            continue
        good, rejected = [], False
        for ev in item.evidence:
            why = _check(ev, task["id"], cache, seen, plan_ids)
            if why is None:
                good.append(ev.model_dump())
            else:
                rejected = True
                notes.append(f'{task["id"]}: {REJECTED} {ev.source}:{ev.id.rsplit("/", 1)[-1]} ({why})')
        row = {"task": task, **item.model_dump(exclude={"task_id", "evidence"}), "evidence": good}
        if rejected:  # part of the story was invented: never act on its blocker
            row.update(blocker="", blocker_ja="")
        if not good:
            if row["status"] != "Chưa đủ bằng chứng":
                notes.append(f'{task["id"]}: "{row["status"]}" không còn bằng chứng → "Chưa đủ bằng chứng"')
            row.update(status="Chưa đủ bằng chứng", blocker="", blocker_ja="", **MANUAL)
        issue = cache.issues.get(task["id"])
        if row["status"] == "Done" and not any(map(_specific, good)) and not (issue and issue["status"] in CLOSED):
            # "Done" drops the task from tomorrow's plan: an open Backlog status alone cannot support it
            notes.append(f'{task["id"]}: "Done" nhưng Backlog vẫn "{issue["status"] if issue else "?"}" và không có '
                         f'tin chat/comment nào được trích → "Chưa đủ bằng chứng"')
            row.update(status="Chưa đủ bằng chứng", blocker="", blocker_ja="", **MANUAL)
        rows.append(row)
    notes += [f"{tid}: không có trong kế hoạch, bỏ qua" for tid in by_id if tid not in {t["id"] for t in plan["tasks"]}]
    return rows, notes


def carry_over(rows: list[dict], day: date) -> list[dict]:
    """carried_days comes from the input plan, so re-running the same day gives the same numbers."""
    for r in rows:
        t = r["task"]
        r["carried_days"] = 0 if r["status"] == "Done" else t.get("carried_days", 0) + 1
        r["overdue"] = r["status"] != "Done" and bool(t.get("due")) and t["due"] < day.isoformat()
    return rows


def flags(r: dict, lang: Literal["vi", "ja"]) -> list[str]:
    n, due, out = r["carried_days"], r["task"].get("due"), []
    if n >= FLAG_DAYS:
        out.append(f"Chuyển tiếp {n} ngày" if lang == "vi" else f"{n}日連続で繰越")
    if r["overdue"]:
        out.append(f"Quá hạn (hạn {due})" if lang == "vi" else f"期限超過（期限 {due}）")
    return out


def suggest(r: dict) -> dict:
    """Tomorrow's action from verified facts only: status, checked blocker, carried_days, due date, plan contact."""
    who = (r["task"].get("contact") or {}).get("name", "")
    late_vi, late_ja = ", ".join(flags(r, "vi")), "、".join(flags(r, "ja"))
    if r["status"] == "Done":
        return {"kind": "close", "who": "", "why_vi": "", "why_ja": ""}
    # verify() already cleared blockers that rest on a rejected quote; a bare issue status ("Open") is not
    # evidence that someone is being waited on, so a nudge needs a verified chat message or comment.
    if r["status"] == "Đang làm" and r["blocker"] and any(map(_specific, r["evidence"])):
        vi, ja = r["blocker"], r["blocker_ja"]
        if not who:
            vi, ja = vi + " (thêm contact vào kế hoạch để agent soạn tin nhắc)", ja + "（連絡先未登録）"
        if late_vi:
            vi, ja = f"{vi}; {late_vi}", f"{ja}（{late_ja}）"
        return {"kind": "follow_up", "who": who, "why_vi": vi, "why_ja": ja}
    if late_vi:
        if not r["evidence"]:
            late_vi, late_ja = late_vi + ", hôm nay chưa có bằng chứng", late_ja + "、本日の根拠なし"
        return {"kind": "escalate", "who": "", "why_vi": late_vi, "why_ja": late_ja}
    if r["status"] == "Chưa đủ bằng chứng":
        return {"kind": "verify", "who": who, "why_vi": "chưa có bằng chứng; hỏi trực tiếp hoặc thêm hints vào kế hoạch",
                "why_ja": "根拠を確認できないため、直接確認いたします"}
    return {"kind": "continue", "who": "", "why_vi": r["next_action_vi"], "why_ja": r["next_action_ja"]}


def ranked(rows: list[dict]) -> list[tuple[dict, dict]]:
    """(row, action) for every open task, most urgent kind first, then longest carried."""
    order = list(ACTIONS)
    pairs = [(r, suggest(r)) for r in rows]
    return sorted([p for p in pairs if p[1]["kind"] != "close"],
                  key=lambda p: (order.index(p[1]["kind"]), -p[0]["carried_days"]))


def _tag(a: dict, lang: Literal["vi", "ja"]) -> str:
    label = ACTIONS[a["kind"]][0 if lang == "vi" else 1]
    who = a["who"] and (f': {a["who"]}' if lang == "vi" else f': {a["who"]}様')
    return f"**[{label}{who}]**"


def _action_line(i: int, r: dict, a: dict, lang: Literal["vi", "ja"]) -> str:
    return f'{i}. {_tag(a, lang)} {r["task"]["id"]} — {a["why_" + lang]}'


def next_plan(rows: list[dict], day: date, owner: str) -> dict:
    tasks = [{**r["task"], "carried_days": r["carried_days"]} for r in rows if r["status"] != "Done"]
    return {"date": (day + timedelta(days=1)).isoformat(), "owner": owner, "tasks": tasks}


def _cite(ev: dict) -> str:
    return f'[{ev["source"]}:{ev["id"].rsplit("/", 1)[-1]}] “{ev["quote"]}”'


NEXT_HEADING = {"vi": "Việc cần làm tiếp (theo ưu tiên)", "ja": "明日の対応（優先順）"}  # web.py frames this section


def render(rows: list[dict], day: date, owner: str, lang: Literal["vi", "ja"]) -> str:
    if lang == "vi":
        out = [f"# Báo cáo ngày {day.isoformat()} – {owner}", ""]
    else:
        out = [f"# 日報 {day.isoformat()} – {owner}", "", "お疲れ様です。本日の業務報告をいたします。", ""]
    todo = ranked(rows)
    if todo:
        out.append(f"## {NEXT_HEADING[lang]}")
        out += [_action_line(i, r, a, lang) for i, (r, a) in enumerate(todo, 1)] + [""]
    for r in rows:
        t = r["task"]
        status = r["status"] if lang == "vi" else STATUS_JA[r["status"]]
        fl = flags(r, lang)
        out.append(f'## {t["id"]} {t["title"]} — **{status}**' + (" ⚠ " + ", ".join(fl) if fl else ""))
        out.append(f'- {"Tóm tắt" if lang == "vi" else "概要"}: {r["summary_" + lang]}')
        blocker = r["blocker"] if lang == "vi" else r["blocker_ja"]
        if blocker:
            out.append(f'- {"Đang chờ" if lang == "vi" else "待ち事項"}: {blocker}')
        a = suggest(r)  # same action as the ranked list, so the model's prose cannot contradict it
        out.append(f'- {"Ngày mai" if lang == "vi" else "明日の予定"}: {_tag(a, lang)} {a["why_" + lang]}'.rstrip())
        out += [f"  - {_cite(ev)}" for ev in r["evidence"]]
        out.append("")
    if lang == "ja":
        out.append("以上、よろしくお願いいたします。")
    return "\n".join(out) + "\n"


def diff(old: list[dict], new: list[dict]) -> list[str]:
    before = {r["task"]["id"]: r["status"] for r in old}
    return [f'{r["task"]["id"]}: {before[r["task"]["id"]]} → {r["status"]}'
            for r in new if r["task"]["id"] in before and before[r["task"]["id"]] != r["status"]]


def save(root: Path, day: date, owner: str, rows: list[dict]) -> tuple[list[str], dict[str, Path]]:
    """Write reports/<day>.* and the next-day plan; return status changes vs the last run of the same day.

    plans/<day+1>.json is overwritten only if nobody edited it since our last proposal; otherwise the new
    proposal stays in reports/<day>.plan_next.json.
    """
    rep_dir, plan_dir = root / "reports", root / "plans"
    rep_dir.mkdir(exist_ok=True)
    plan_dir.mkdir(exist_ok=True)
    stem = rep_dir / day.isoformat()
    js = stem.with_suffix(".json")
    changes = diff(json.loads(js.read_text(encoding="utf-8")), rows) if js.exists() else []
    js.write_text(json.dumps([{**r, "action": suggest(r)} for r in rows], ensure_ascii=False, indent=2),
                  encoding="utf-8")
    paths = {"json": js}
    for lang in ("vi", "ja"):
        paths[lang] = rep_dir / f"{day.isoformat()}.{lang}.md"
        paths[lang].write_text(render(rows, day, owner, lang), encoding="utf-8")  # type: ignore[arg-type]
    nxt = next_plan(rows, day, owner)
    proposal, target = rep_dir / f"{day.isoformat()}.plan_next.json", plan_dir / f'{nxt["date"]}.json'
    untouched = not target.exists() or (proposal.exists() and target.read_bytes() == proposal.read_bytes())
    text = json.dumps(nxt, ensure_ascii=False, indent=2)
    proposal.write_text(text, encoding="utf-8")
    if untouched:
        target.write_text(text, encoding="utf-8")
    paths["plan"] = target if untouched else proposal
    return changes, paths
