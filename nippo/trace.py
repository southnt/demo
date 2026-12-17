"""What `nippo web` shows of LangChain and LangGraph at work, read back from the day's checkpoints.

- agent_trace: the create_agent loop inside gather, one block per attempt: model turns, the tools each turn
  asked for (by tool_call_id), how many records came back, the DailyReport it returned, and on a retry what
  Python sent back and that the agent continued the same conversation.
- checkpoints: one row per saved checkpoint: the node that just ran, the State fields it changed and the
  values the next edge was decided on.
- LEGEND: course concept → where it shows on the page → where it lives in the code.

Metadata only: tool names, the model's own arguments, counts and ids. Tool results (chat text, Backlog
fields) are counted, never shown. The model writes `query` itself, so it may repeat a few words it read in
chat; it is cut at MAX_ARG characters. Everything is escaped.
"""

from __future__ import annotations

import html
import json
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from nippo.report import REJECTED, SKIPPED, DailyReport
from nippo.sources import to_ict

esc = html.escape
MAX_ARG = 60  # a query longer than this is cut on the page
OUTPUT_TOOL = DailyReport.__name__  # ToolStrategy (DeepSeek): the report comes back as a call to this tool


def _short(s: Any) -> str:
    s = " ".join(str(s).split())
    return esc(s if len(s) <= MAX_ARG else s[:MAX_ARG - 1] + "…")


def _count(msg: ToolMessage | None) -> str:
    """What a tool call returned, as a count. The content itself is never put on the page."""
    if msg is None:
        return "chưa có kết quả"
    if getattr(msg, "status", "success") == "error":
        return "lỗi"
    text = msg.content if isinstance(msg.content, str) else ""
    try:
        data = json.loads(text)
    except ValueError:
        return "không có"
    if isinstance(data, list):
        return f"{len(data)} tin"
    return "1 issue" if isinstance(data, dict) else "không có"


def _attempts(messages: list[Any]) -> list[list[Any]]:
    """Split the agent conversation into gather attempts: the first message asks for the report, each later
    attempt starts at check's feedback (named "check"; checkpoints from older code: any HumanMessage)."""
    named = any(isinstance(m, HumanMessage) and m.name == "check" for m in messages)
    parts: list[list[Any]] = []
    for i, m in enumerate(messages):
        if isinstance(m, HumanMessage) and (i == 0 or not named or m.name == "check"):
            parts.append([])
        if parts:
            parts[-1].append(m)
    return parts


def _after(hist: list[Any], node: str) -> list[Any]:
    """Checkpoints saved right after `node` ran, oldest first (hist is newest first, as LangGraph returns it)."""
    old = list(reversed(hist))
    return [s for prev, s in zip(old, old[1:]) if node in prev.next]


def _turns(part: list[Any], results: dict[str, ToolMessage]) -> tuple[str, int, int]:
    rows, turns, calls = [], 0, 0
    for m in part:
        if not isinstance(m, AIMessage):
            continue
        turns += 1
        if not m.tool_calls:
            rows.append(f'<tr><td>{turns}</td><td colspan="4">trả kết quả cuối (structured output)</td></tr>')
        for c in m.tool_calls:
            if c["name"] == OUTPUT_TOOL:
                rows.append(f'<tr><td>{turns}</td><td colspan="4">trả kết quả cuối (structured output qua tool '
                            f'<code>{OUTPUT_TOOL}</code>)</td></tr>')
                continue
            calls += 1
            a = c.get("args", {})
            rows.append(f'<tr><td>{turns}</td><td><code>{esc(c["name"])}</code></td><td>{_short(a.get("task_id", ""))}</td>'
                        f'<td>{_short(a.get("query", ""))}</td><td>{_count(results.get(c.get("id", "")))}</td></tr>')
    table = ('<div class="scroll"><table><tr><th>Lượt model</th><th>Tool</th><th>task_id</th><th>query</th>'
             f'<th>Kết quả</th></tr>{"".join(rows)}</table></div>') if rows else ""
    return table, turns, calls


def agent_trace(hist: list[Any]) -> str:
    if not hist:
        return ""
    msgs = hist[0].values.get("messages") or []
    parts = _attempts(msgs)
    if not parts:
        return ""
    results = {m.tool_call_id: m for m in msgs if isinstance(m, ToolMessage)}
    gathered, retries = _after(hist, "gather"), [s for s in _after(hist, "check") if s.values.get("retry")]
    blocks, total_turns, total_calls, before = [], 0, 0, 0
    for k, part in enumerate(parts, 1):
        table, turns, calls = _turns(part, results)
        total_turns, total_calls = total_turns + turns, total_calls + calls
        items = (gathered[k - 1].values.get("report") or {}).get("items") or [] if k <= len(gathered) else None
        out = f"DailyReport có {len(items)} việc" if items is not None else "chưa trả kết quả"
        head = f"Lần {k}: {turns} lượt model, {calls} tool call → {out}"
        intro = "<p>Đầu vào: yêu cầu viết báo cáo hôm nay, kế hoạch nằm trong system prompt.</p>"
        if k > 1:
            s = retries[k - 2].values if k - 2 < len(retries) else {}
            fix = s.get("fix_ids", [])
            kept = [r["task"]["id"] for r in s.get("rows", []) if r["task"]["id"] not in fix]
            sent = [n for n in s.get("notes", []) if REJECTED in n or SKIPPED in n]
            intro = (f'<p><b>check → gather:</b> Python trả lại {len(fix)} việc ({_short(", ".join(fix))}), '
                     f'giữ nguyên {len(kept)} việc đã đạt ({_short(", ".join(kept))}).</p>'
                     + ("<ul>" + "".join(f"<li>{esc(n)}</li>" for n in sent) + "</ul>" if sent else "")
                     + f"<p>Cùng hội thoại: model nhận lại {before} tin nhắn của lần trước (cả kết quả tool), "
                       "rồi đến phản hồi này. Trích dẫn đã lấy ở lần trước vẫn được chấp nhận.</p>")
        blocks.append(f"<details open><summary>{esc(head)}</summary>{intro}{table}</details>")
        before += len(part)
    seen = hist[0].values.get("seen") or {}
    tail = (f'<p class="sub">check chỉ chấp nhận trích dẫn từ {sum(map(len, seen.values()))} bản ghi mà tool đã trả '
            f"cho {len(seen)} việc (State.seen).</p>") if seen else ""
    # closed by default: the daily flow does not need it; the summary keeps the counts in view
    return ('<details class="trace"><summary><h2>Bên trong gather: agent LangChain</h2>'
            f'<span class="sub">{len(parts)} lần chạy · {total_turns} lượt model · {total_calls} tool call</span></summary>'
            '<p class="sub">create_agent lặp model ⇄ tool đến khi trả DailyReport · chỉ hiện tên tool, tham số và số đếm</p>'
            f'{"".join(blocks)}{tail}</details>')


def _route(node: str, v: dict) -> str:
    """The State values the edge after `node` was decided on."""
    if node == "check":
        return f'retry={v.get("retry")} · fix_ids={", ".join(v.get("fix_ids", [])) or "[]"} · attempts={v.get("attempts")}'
    if node == "finalize":
        t = v.get("target")
        return f'followup={v.get("followup")} · target={t["task"]["id"] if t else None}'
    if node == "review":
        return f'decision.type={(v.get("decision") or {}).get("type")} · redrafts={v.get("redrafts", 0)}'
    if node == "gather":
        return f'attempts={v.get("attempts")}'
    return f'followup={v.get("followup")}' if node == "__start__" else ""


def _changed(prev: dict, now: dict) -> str:
    out = []
    for k in now:
        if now[k] == prev.get(k):
            continue
        if k == "messages":
            out.append(f"messages +{len(now[k]) - len(prev.get(k) or [])}")
        else:
            out.append(k)
    return ", ".join(out)


DAILY_WHERE = "mỗi ngày một thread trong .checkpoints/runs.sqlite"


def checkpoints(hist: list[Any], thread: str, where: str = DAILY_WHERE,
                route: Callable[[str, dict], str] | None = None) -> str:
    """Checkpoint table, oldest first. `where`: how threads map to runs; `route`: the State a node's outgoing edge read."""
    route = route or _route
    old, rows, prev = list(reversed(hist)), [], None
    for s in old:
        node = ", ".join(prev.next) if prev else "input"
        nxt = ", ".join(s.next) or "kết thúc"
        if s.interrupts:
            nxt += " ⏸ interrupt()"
        when = to_ict(s.created_at).strftime("%H:%M:%S") if s.created_at else ""
        rows.append(f'<tr><td>{esc(str(s.metadata.get("step")))}</td><td>{esc(when)}</td><td><code>{esc(node)}</code></td>'
                    f'<td>{esc(_changed(prev.values if prev else {}, s.values))}</td>'
                    f'<td>{esc(route(node, s.values))}</td><td>{esc(nxt)}</td></tr>')
        prev = s
    return (f'<details class="cps"><summary>{len(hist)} checkpoint (lưu sau mỗi node)</summary>'
            f'<p class="sub">thread <code>{esc(thread)}</code>: {esc(where)}</p>'
            '<div class="scroll"><table><tr><th>Bước</th><th>Giờ (ICT)</th><th>Node vừa chạy</th>'
            f'<th>Trường State đã đổi</th><th>Giá trị quyết định nhánh</th><th>Tiếp theo</th></tr>{"".join(rows)}'
            "</table></div></details>")


_CONCEPTS = [
    ("StateGraph, node, edge", "Đồ thị ở trên", "graph.py: build_graph"),
    ("Conditional edge, vòng lặp", "Nét đứt; gather ×2 (check → gather); draft ⇄ review", "graph.py: build_graph"),
    ("State (TypedDict)", "Cột “Trường State đã đổi” trong bảng checkpoint", "graph.py: State"),
    ("Runtime context", "Không hiện: model, tool, dữ liệu ngày, không lưu vào checkpoint", "graph.py: Deps"),
    ("create_agent, @tool, tool calling", "“Bên trong gather”: lượt model, tool, tham số", "agent.py: build_report_agent, make_tools"),
    ("Structured output", "“DailyReport có N việc”; draft trả Draft", "agent.py: output_format (Claude: ProviderStrategy, DeepSeek: ToolStrategy), report.py: DailyReport"),
    ("Bộ nhớ ngắn hạn", "Lần 2 nhận lại hội thoại của lần 1; dùng lại kết quả tool", "graph.py: State.messages, State.seen, check"),
    ("Checkpointer, thread_id", "Bảng checkpoint; mỗi ngày một thread", "graph.py: open_checkpointer, thread_config"),
    ("Human-in-the-loop", "Thẻ duyệt: interrupt() dừng, nút bấm gửi Command(resume=…)", "graph.py: review; web.py: act"),
    ("Streaming", "Chỉ ở dòng lệnh: stream_mode custom + updates, subgraphs", "__main__.py: _drive; agent.py: _emit"),
    ("MCP adapters", "Lệnh nippo fetch lấy chat và Backlog", "sources.py: fetch_day"),
]
_NOT_USED = ("Không dùng: LangGraph Store (kế hoạch ngày sau nằm ở plans/*.json), Send, RetryPolicy, middleware, "
             "time travel có ghi. LangSmith tắt mặc định. Lệnh run mới xóa thread cũ của ngày đó; resume thì tiếp tục thread.")

LEGEND = ('<details class="legend-map"><summary>LangChain/LangGraph trong app này</summary><div class="scroll"><table>'
          "<tr><th>Khái niệm</th><th>Thấy ở đâu trên trang</th><th>Trong code</th></tr>"
          + "".join(f"<tr><td>{esc(a)}</td><td>{esc(b)}</td><td><code>{esc(c)}</code></td></tr>" for a, b, c in _CONCEPTS)
          + f"</table></div><p>{esc(_NOT_USED)}</p></details>")
