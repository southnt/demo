"""The whole run as one LangGraph graph: the parts plain Python glue cannot show.

    gather ──► check ──(rejected or skipped tasks, once)──► gather
                 └──► finalize ──(--followup and a blocked task)──► draft ──► review ⏸ ──► write
                         └──► END (no --followup / no target)       ▲──(redo, once)──┘  └──► END (cancel)
- gather runs the create_agent report agent as a nested subgraph; its tool events stream to the CLI.
- check is plain Python (verify); a cycle sends rejected or skipped tasks back to the agent, which continues
  the same conversation (State.messages). After that one retry, check goes on to finalize whatever is left.
- review pauses with interrupt(). The checkpointer saves state after every node, so the pause survives
  a restart: `nippo resume` continues it later without re-running gather.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, TypedDict

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from nippo.agent import (
    FINISH_WITH,
    LIMITS,
    MAX_TURNS,
    AgentStopped,
    build_report_agent,
    output_format,
)
from nippo.delivery import (
    CHANNELS,
    audience,
    body_problem,
    default_channel,
    missing,
    replace_unsent,
    write_approval,
)
from nippo.report import (
    REJECTED,
    SKIPPED,
    DailyReport,
    carry_over,
    ranked,
    save,
    verify,
)
from nippo.sources import DayCache

MAX_RETRY = 1    # extra report attempts after Python rejects citations
MAX_REDRAFT = 1  # extra drafts after the reviewer asks for a rewrite
LANG = {"ja": "polite business Japanese (敬語)", "vi": "polite Vietnamese"}
# Characters that can redraw a terminal line (\r, ESC…) or hide/reorder text (bidi, zero-width).
# Code points as numbers so this source file holds no invisible characters itself.
_RANGES = [(0x00, 0x08), (0x0B, 0x1F), (0x7F, 0x9F), (0x061C, 0x061C), (0x180E, 0x180E), (0x200B, 0x200F),
           (0x2028, 0x202E), (0x2060, 0x2064), (0x2066, 0x2069), (0xFEFF, 0xFEFF)]
_CTRL = "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _RANGES)
_BODY_BAD, _HEADER_BAD = re.compile(f"[{_CTRL}]"), re.compile(f"[{_CTRL}\t\n]")
_BAD_NAME = re.compile(r'[\\/:*?"<>|]|^\.|^$')  # the task id becomes outbox/<day>/<id>.md (Windows-safe too)


def clean_text(s: str) -> str:
    """Draft text as both the preview and the saved file show it: newlines kept, other controls made visible."""
    return _BODY_BAD.sub(lambda m: f"\\u{ord(m.group()):04x}", s.replace("\r\n", "\n").strip())


def one_line(s: str) -> str:
    return " ".join(clean_text(s).split())


def _to(contact: dict) -> str:
    return f'{contact["name"]} <{contact.get("email") or ""}>'


def _header_ok(task: dict) -> bool:
    """Plan fields that become the file name and the To: line must not add lines or hide text."""
    c = task.get("contact") or {}
    head = f'{task["id"]}{c.get("name") or ""}{c.get("email") or ""}'
    return not _BAD_NAME.search(task["id"]) and not _HEADER_BAD.search(head)


def lazy_drafter(make_model: Callable[[], BaseChatModel]) -> Any:
    """A drafter that builds its model only if a redo actually needs one (resume after a plain approval)."""
    return RunnableLambda(lambda inp, config: make_drafter(make_model()).invoke(inp, config))


def plan_id(note: str, ids: Iterable[str]) -> str:
    """The task a verify() note is about; ids may contain ':' so match the known ids, longest first."""
    return next((i for i in sorted(ids, key=len, reverse=True) if note.startswith(f"{i}: ")), "")


class Draft(BaseModel):
    subject: str = Field(description="One short line")
    body: str


class State(TypedDict, total=False):
    followup: bool               # input: draft a follow-up after the report
    messages: list[AnyMessage]   # report agent conversation, kept so a retry continues it
    seen: dict[str, list[str]]   # record ids each task's tool calls returned; verify() accepts only these
    attempts: int
    report: dict
    rows: list[dict]
    notes: list[str]
    retry: bool
    fix_ids: list[str]           # tasks sent back to the agent; only these are re-checked on the retry
    changes: list[str]
    skipped: str                 # why no follow-up was drafted although one was asked for
    paths: dict[str, str]
    target: dict | None          # the one blocked row picked for a follow-up; its contact comes from the plan
    channel: str                 # where the follow-up would go (delivery.CHANNELS); the draft is written for it
    draft: dict
    feedback: str
    redrafts: int
    decision: dict
    saved: str


@dataclass
class Deps:
    """Per-run objects, passed as runtime context. Not checkpointed: `resume` rebuilds them.

    A resume after the report needs only day and root (plus drafter for a redo), not the day's data files.
    """

    day: date
    root: Path
    drafter: Any = None
    agent: Any = None
    seen: dict[str, set[str]] = field(default_factory=dict)  # the agent's tools write into this same dict
    cache: DayCache | None = None
    plan: dict | None = None


def make_drafter(model: BaseChatModel) -> Any:
    fmt = output_format(model, Draft)
    finish = FINISH_WITH.format(tool=Draft.__name__) if isinstance(fmt, ToolStrategy) else ""
    return create_agent(model, [], response_format=fmt,
                        system_prompt="You draft one short, polite follow-up message. Nothing is sent." + finish)


def make_deps(model: BaseChatModel, cache: DayCache, plan: dict, root: Path) -> Deps:
    agent, seen = build_report_agent(model, cache, plan)
    return Deps(cache.day, root, make_drafter(model), agent, seen, cache, plan)


def run_agent(agent: Any, messages: list, wanted: str) -> dict:
    """Invoke a create_agent graph with a cap on model turns; fail clearly instead of looping or crashing."""
    try:
        out = agent.invoke({"messages": messages}, LIMITS)
    except GraphRecursionError as exc:
        raise AgentStopped(f"Agent đã dùng hết {MAX_TURNS} lượt model mà chưa trả {wanted}; không lưu gì") from exc
    if out.get("structured_response") is None:  # ToolStrategy: the model answered in plain text
        raise AgentStopped(f"Model kết thúc mà không trả {wanted}; không lưu gì")
    return out


def answered(messages: list) -> list:
    """Tool calls without a result break the next request (Anthropic format). ToolStrategy returns as soon as
    the output tool is called, so a real tool called in the same turn never ran: record that it did not."""
    done = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    missing = [c for m in messages if isinstance(m, AIMessage) for c in m.tool_calls if c["id"] not in done]
    return [*messages, *(ToolMessage("Not executed: the report was returned in the same turn.", tool_call_id=c["id"],
                                     name=c["name"], status="error") for c in missing)]


def gather(state: State, runtime: Runtime[Deps]) -> State:
    d = runtime.context
    d.seen.clear()  # reused Deps must not let a new run cite records an earlier run retrieved
    for task, ids in state.get("seen", {}).items():  # a retry may cite what the first attempt retrieved
        d.seen.setdefault(task, set()).update(ids)
    out = run_agent(d.agent, state.get("messages") or [HumanMessage("Write today's report.")], "DailyReport")
    return {"messages": out["messages"], "report": out["structured_response"].model_dump(),
            "seen": {k: sorted(v) for k, v in d.seen.items()}, "attempts": state.get("attempts", 0) + 1}


def check(state: State, runtime: Runtime[Deps]) -> State:
    d = runtime.context
    seen = {k: set(v) for k, v in state["seen"].items()}
    rows, notes = verify(DailyReport.model_validate(state["report"]), d.cache, d.plan, seen)
    redo = set(state.get("fix_ids", []))
    if redo:  # retry: keep first-pass rows that already passed, take the new answer only for the sent-back tasks
        rows = [new if new["task"]["id"] in redo else old for new, old in zip(rows, state["rows"])]
        ids = [t["id"] for t in d.plan["tasks"]]
        notes = ([n for n in state["notes"] if plan_id(n, ids) not in redo] +
                 [n for n in notes if plan_id(n, ids) in redo])
    fixable = [n for n in notes if REJECTED in n or SKIPPED in n]
    if not fixable or state["attempts"] > MAX_RETRY:
        return {"rows": rows, "notes": notes, "retry": False, "fix_ids": []}
    ask = ("Python checked your report and rejected:\n" + "\n".join(f"- {n}" for n in fixable) +
           "\nFix only these tasks. Look first in the tool results you already have and copy quotes verbatim; "
           "call a tool again only if those results do not contain what you need. Drop any claim you cannot quote. "
           "Then return the FULL report; the other tasks are already accepted.")
    fix_ids = sorted({plan_id(n, [t["id"] for t in d.plan["tasks"]]) for n in fixable} - {""})
    return {"rows": rows, "notes": notes, "retry": True, "fix_ids": fix_ids,
            "messages": [*answered(state["messages"]), HumanMessage(ask, name="check")]}  # name: web trace splits attempts


def finalize(state: State, runtime: Runtime[Deps]) -> State:
    d = runtime.context
    rows = carry_over([dict(r) for r in state["rows"]], d.day)
    changes, paths = save(d.root, d.day, d.plan["owner"], rows)
    wanted = [r for r, a in ranked(rows) if a["kind"] == "follow_up" and a["who"]]
    target = next((r for r in wanted if _header_ok(r["task"])), None)
    skipped = "" if target or not wanted else \
        f'{wanted[0]["task"]["id"]}: id hoặc contact trong kế hoạch có ký tự xuống dòng/điều khiển; không soạn tin.'
    return {"rows": rows, "changes": changes, "paths": {k: str(p) for k, p in paths.items()}, "target": target,
            "skipped": skipped, "channel": default_channel(target["task"]) if target else ""}


def draft(state: State, runtime: Runtime[Deps]) -> State:
    r, c = state["target"], state["target"]["task"]["contact"]
    where = audience(state.get("channel") or default_channel(r["task"]), r["task"])
    lang = LANG.get(c.get("lang", "vi"), LANG["vi"])
    if r.get("purpose") or not r["blocker"]:  # the human picked this task and said what to tell
        ask = (f'Task {r["task"]["id"]} "{r["task"]["title"]}" (status: {r["status"]}; {r.get("summary_vi", "")}). '
               f'Write a short message to {c["name"]} in {lang}. What to tell them: '
               f'{r.get("purpose") or r.get("next_action_vi", "")}. ')
    else:
        ask = (f'Task {r["task"]["id"]} "{r["task"]["title"]}" is blocked: {r["blocker"]}. Write a short follow-up '
               f'to {c["name"]} in {lang} asking for an expected date. ')
    ask += f"It will be {where} Plain text only: no @mentions, no HTML or other tags, no links."
    if state.get("feedback"):
        ask += f'\n\nThe reviewer sent back your previous draft:\n{state["draft"]["body"]}\nFeedback: {state["feedback"]}'
    out = run_agent(runtime.context.drafter, [HumanMessage(ask)], "Draft")["structured_response"]
    return {"draft": {"subject": one_line(out.subject), "body": clean_text(out.body)}}


def review(state: State) -> State:
    """Pause for a human. On resume this node re-runs from the top and interrupt() returns the decision."""
    r, redrafts = state["target"], state.get("redrafts", 0)
    t = r["task"]
    # Python cannot tell whether a real quote means "waiting": show the human the claim and its checked sources.
    basis = [f'{e["source"]}:{e["id"].rsplit("/", 1)[-1]} "{one_line(e["quote"])}"' for e in r["evidence"]]
    channel = state.get("channel") or default_channel(t)
    decision = interrupt({"task_id": t["id"], "to": _to(t["contact"]), **state["draft"],
                          "blocker": one_line(r["blocker"]), "purpose": one_line(r.get("purpose", "")), "basis": basis, "can_redo": redrafts < MAX_REDRAFT,
                          "channel": channel, "channels": {k: missing(k, t) for k in CHANNELS},
                          "send_problem": body_problem(state["draft"]["body"])})
    kind = decision.get("type") if isinstance(decision, dict) else None
    if kind == "channel" and decision.get("channel") in CHANNELS and decision["channel"] != channel:
        # another audience needs another text: a fresh draft, not counted as the reviewer's one redo
        return {"decision": {"type": "redo"}, "channel": decision["channel"], "feedback": ""}
    if kind == "approve":
        return {"decision": {"type": "approve"}}
    body = clean_text(str(decision.get("body", ""))) if kind == "edit" else ""
    if body:
        return {"decision": {"type": "edit"}, "draft": {**state["draft"], "body": body}}
    if kind == "redo" and redrafts < MAX_REDRAFT:
        return {"decision": {"type": "redo"}, "feedback": str(decision.get("message", "")), "redrafts": redrafts + 1}
    return {"decision": {"type": "cancel"}}  # explicit cancel, redo over the limit, or anything malformed


def write(state: State, runtime: Runtime[Deps]) -> State:
    """Publish the file whole or not at all, never over an existing one: a failed write can be resumed."""
    d, t = runtime.context, state["target"]["task"]
    if not _header_ok(t):  # also guards checkpoints saved by older code
        return {"saved": f'{t["id"]}: id hoặc contact không hợp lệ; không ghi.'}
    outbox = d.root / "outbox" / d.day.isoformat()
    outbox.mkdir(parents=True, exist_ok=True)
    path, tmp = outbox / f'{t["id"]}.md', outbox / f'.{t["id"]}.tmp'  # fixed name: a crash leaves one, reused
    channel = state.get("channel") or default_channel(t)
    subject, body = one_line(state["draft"]["subject"]), clean_text(state["draft"]["body"])  # idempotent
    text = (f'To: {_to(t["contact"])}\nTask: {t["id"]}\nSubject: {subject}\nChannel: {channel}\n\n{body}\n')
    try:
        tmp.write_text(text, encoding="utf-8")
        try:
            os.link(tmp, path)  # atomic, and fails instead of overwriting
        except FileExistsError:
            # same text: our own earlier write whose approval record failed (disk) → finish it below. Other text:
            # an earlier approval of this task; keep it if a send has started, else archive it and save this one
            if path.read_text(encoding="utf-8") != text:
                if not replace_unsent(outbox, t["id"]):
                    return {"saved": f"{path} đã được gửi (hoặc đang không rõ); không ghi đè, bản này không được lưu."}
                os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    write_approval(outbox, d.day, t, channel, subject, body)  # what a later, separate Send may deliver
    return {"saved": f"Đã lưu bản nháp đã duyệt (chưa gửi): {path}"}


def awaiting_write(st: Any) -> bool:
    """Approved, but the outbox write failed (disk full, permissions…): resume can finish it without a model."""
    return st.next == ("write",) and st.values.get("decision", {}).get("type") in ("approve", "edit")


def awaiting_draft(st: Any) -> bool:
    """The drafter failed (network, bad output) on the first draft or a redo: resume can draft again."""
    return st.next == ("draft",)


# What each node does, for people: `nippo web` shows it on hover. A test keeps it in step with build_graph.
NODE_HELP = {
    "__start__": "Bắt đầu một lần chạy. Mỗi ngày là một thread riêng trong checkpoint (.checkpoints/).",
    "gather": "Agent báo cáo (LangChain create_agent + Claude hoặc DeepSeek) tự chọn gọi tool search_chat và get_backlog_issue; "
              "một lượt model có thể yêu cầu nhiều tool. Model và tool lặp lại đến khi model trả báo cáo theo khuôn "
              "DailyReport (structured output). Khi bị check trả lại, agent tiếp tục cùng hội thoại và chỉ sửa các "
              "việc bị trả về.",
    "check": "Python kiểm chứng, không dùng model: mỗi trích dẫn phải nằm trong một trường của bản ghi mà tool đã "
             "trả cho đúng việc đó (không phân biệt hoa/thường, khoảng trắng được chuẩn hóa). Done phải có ít nhất "
             "một tin chat/comment được trích, hoặc Backlog đã Resolved/Closed. Có trích dẫn bị loại hoặc việc bị "
             f"bỏ sót thì trả về gather (tối đa {MAX_RETRY} lần); hết lỗi hoặc hết lượt sửa thì sang finalize.",
    "finalize": "Python tính số ngày chuyển tiếp và hạn, chọn việc cần làm ngày mai cho từng việc, ghi báo cáo tiếng "
                "Việt và tiếng Nhật vào reports/, so sánh với lần chạy trước. Có --followup và có việc bị chặn với "
                "người liên hệ hợp lệ trong kế hoạch thì sang draft; không thì kết thúc.",
    "draft": "Model soạn một tin nhắc ngắn, lịch sự cho người đang chặn việc (structured output: Draft), viết cho "
             "đúng kênh sẽ gửi: comment Backlog (nhiều người đọc) hoặc tin nhắn riêng. Người nhận lấy từ kế hoạch, "
             "không do model chọn. Model không có công cụ gửi.",
    "review": "Dừng chờ người duyệt (interrupt). Trạng thái nằm trong checkpoint nên tắt máy vẫn tiếp tục được. "
              f"Duyệt hoặc Sửa thì sang write, Soạn lại thì về draft (tối đa {MAX_REDRAFT} lần), Đổi kênh thì soạn "
              "lại cho kênh mới (không tính lượt); Hủy, hoặc soạn lại quá giới hạn, thì kết thúc.",
    "write": "Ghi bản nháp đã duyệt vào outbox/<ngày>/ kèm file duyệt (.approved.json): ghi trọn hoặc không ghi "
             "gì. Bản duyệt trước của cùng việc được cất sang .old.* nếu chưa gửi; đã gửi thì không ghi đè. "
             "Không gửi tin: gửi là nút riêng trên trang web, bấm sau khi duyệt.",
    "__end__": "Kết thúc lần chạy.",
}
# Labels for the one fork a viewer cannot guess from the node names; web.py draws them. Routing does not use them.
EDGE_LABELS = {("finalize", "draft"): "Soạn tin", ("finalize", "__end__"): "Không soạn"}
assert all(re.fullmatch(r"\w+(?: \w+)*", v) for v in EDGE_LABELS.values()), "words only: mermaid syntax breaks"


def build_graph(checkpointer: BaseCheckpointSaver | None = None) -> Any:
    g = StateGraph(State, context_schema=Deps)
    for fn in (gather, check, finalize, draft, review, write):
        g.add_node(fn.__name__, fn)
    g.add_edge(START, "gather")
    g.add_edge("gather", "check")
    g.add_conditional_edges("check", lambda s: "gather" if s["retry"] else "finalize", ["gather", "finalize"])
    g.add_conditional_edges("finalize", lambda s: "draft" if s.get("followup") and s.get("target") else END,
                            ["draft", END])
    g.add_edge("draft", "review")
    g.add_conditional_edges("review", lambda s: {"approve": "write", "edit": "write", "redo": "draft"}.get(
        s["decision"]["type"], END), ["write", "draft", END])
    g.add_edge("write", END)
    return g.compile(checkpointer=checkpointer)


def open_checkpointer(root: Path) -> SqliteSaver:
    folder = root / ".checkpoints"
    folder.mkdir(exist_ok=True)
    return SqliteSaver(sqlite3.connect(folder / "runs.sqlite", check_same_thread=False))


def thread_config(day_iso: str) -> dict:
    return {"configurable": {"thread_id": f"nippo-{day_iso}"}}
