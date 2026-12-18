"""A compact execution view for the active branch. Each row uses the checkpoint written by that node."""
from __future__ import annotations

import json
from html import escape
from typing import Any

from nippo.review.delta import stamp
from nippo.review.lgview import last_path, restored, short_id

LABELS = {
    "scope": "Đọc cấu hình và giới hạn",
    "fetch": "Đọc Backlog, lưu snapshot",
    "compare": "So sánh hai lần đọc cùng dự án",
    "scan": "Kiểm tra hạn và các trường trống",
    "brief": "Tóm tắt các ticket cần chú ý",
    "understand": "Phân tích yêu cầu",
    "answer": "Trả lời từ dữ liệu đã kiểm tra",
    "apply_change": "Áp dụng bộ lọc đã duyệt",
    "validate": "Kiểm tra ticket và người nhận",
    "record": "Lưu bản duyệt trước khi gửi",
    "review": "Chờ câu hỏi hoặc thao tác nhắc",
    "confirm": "Chờ duyệt phạm vi mới",
}


def _step(name: str, kind: str, event: dict, values: dict) -> str:
    label = LABELS.get(name, name)
    role, cls = "Python", "code"
    details = []
    if kind == "here":
        role, cls = "Bạn", "human"
        details.append("interrupt()")
    elif kind == "resumed":
        role, cls = "Bạn", "resume"
        label = "Tiếp tục từ điểm dừng"
        details.append("Command(resume=…)")
    elif name == "fetch":
        c = values.get("coverage", {})
        details.append(f'{c.get("got", "–")}/{c.get("want", "–")} ticket')
    elif name == "scan":
        stats = values.get("stats", {})
        details.append(f'{stats.get("tickets", "–")} ticket có vấn đề trong {stats.get("in_scope", "–")} ticket')
    if "calls" in event:
        details.append(f'Python · {event["calls"]} lượt đọc Chat · {event["messages"]} tin')
    if event.get("schema"):
        role, cls = "LangChain", "agent"
        details.append(f'{event["model"]} · {event["strategy"]}')
        if event.get("structured"):
            details.append(f'{event["turns"]} lượt model')
            if "tokens" in event:
                details.append(f'{event["tokens"]:,} token')
            if "cost_usd" in event:
                details.append(f'CLI · {event["cost_usd"]:.5f} USD')
            for result in event["tools"]:
                details.append(f'Tool · {result["name"]} · {result["status"]}')
            details.append(f'✓ {event["schema"]}')
        else:
            details.append("Không nhận được đầu ra hợp lệ")
    via = event.get("via")
    if via and via != "model":
        details.append(via)
    if event.get("intent"):
        details.append(event.get("query") or event["intent"])
    if "kept" in event:
        details.append(f'Python giữ {event["kept"]} ý')
    if event.get("dropped"):
        details.append(f'Loại {event["dropped"]} ý')
    if not event and kind == "ran" and name in ("brief", "understand", "answer"):
        role = "—"
        details.append("Checkpoint cũ chưa ghi thông tin model")
    duration = ""
    if "ms" in event:
        ms = event["ms"]
        duration = "< 0.1 ms" if ms == 0 else f"{ms:g} ms" if ms < 1000 else f"{ms / 1000:.2f} s"
    info = "".join(f"<span>{escape(str(t))}</span>" for t in details)
    return (f'<li class="op-{cls}"><div><code>{escape(name)}</code><b>{role}</b><small>{escape(duration)}</small></div>'
            f'<p>{escape(label)}</p><div class="facts">{info}</div></li>')


def inspector(chain: list[Any], hist: list[Any], diff: str, cps: str) -> str:
    from nippo.review.lgview import fork_point

    if not chain or not chain[0].interrupts:
        return ""
    path = last_path(chain)
    start, old = fork_point(chain, hist)
    completed = sum(kind != "here" for _, kind in path)
    checkpoints = iter(reversed(chain[:completed]))
    rows = []
    for name, kind in path:
        values = next(checkpoints).values if kind != "here" else {}
        event = values.get("execution", {})
        rows.append(_step(name, kind, event if event.get("node") == name else {}, values))
    checkpoint = short_id(chain[0].config["configurable"]["checkpoint_id"])
    intro = "Lần thực thi gần nhất"
    context = ""
    if start and old:
        intro = "Nhánh mới · khôi phục từ checkpoint"
        source = short_id(start.config["configurable"]["checkpoint_id"])
        previous = short_id(old.config["configurable"]["checkpoint_id"])
        route = " → ".join(name for name, _ in last_path(chain[1:]))
        context = (f'<div class="fork-context">Nhánh cũ <code>{escape(previous)}</code> vẫn được lưu.'
                   f'<br>Khôi phục tại <code>{escape(source)}</code> · {escape(route)}'
                   '<br>Không chạy lại các bước trước. Xem State diff để so sánh.</div>')
    tabs = [("route", "Đường đi"), ("map", "Toàn đồ thị"), ("state", "State diff"), ("history", f"Checkpoint ({len(chain)})")]
    buttons = "".join(f'<button type="button" data-view="{key}" aria-pressed="false">{txt}</button>' for key, txt in tabs)
    return (f'<div class="inspect-menu" hidden role="group" aria-label="Xem hoạt động agent">{buttons}</div>'
            f'<section class="inspect-panel" data-panel="route"><div class="inspect-intro">{intro}'
            f'<code>SQLite · {escape(checkpoint)}</code></div>{context}<ol class="execution">{"".join(rows)}</ol></section>'
            f'<section class="inspect-panel" data-panel="state">{diff or "<p>State chưa thay đổi.</p>"}</section>'
            f'<section class="inspect-panel" data-panel="history">{cps}</section>')


def node_details(chain: list[Any]) -> tuple[dict, str]:
    """Only show the last completed execution on this branch. Never dump an entire checkpoint."""
    from nippo.review.graph import NODE_HELP

    latest = {}
    templates = []
    for child, parent in zip(chain, chain[1:], strict=False):
        if restored(child, parent) or len(parent.next) != 1:
            continue
        name = parent.next[0]
        if name in latest or name not in NODE_HELP or name.startswith("__"):
            continue
        values = child.values
        event = values.get("execution") or {}
        if event.get("node") != name:
            event = {}
        latest[name] = event
        checkpoint = short_id(child.config["configurable"]["checkpoint_id"])
        rows = [("Checkpoint", checkpoint)]
        if "ms" in event:
            rows.append(("Thời gian", f'{event["ms"]} ms'))
        if event.get("schema"):
            rows.extend([("Model", event["model"]), ("Strategy", event["strategy"]),
                         ("Schema", event["schema"] if event.get("structured") else "Đầu ra không hợp lệ")])
            for tool in event.get("tools", []):
                rows.append(("Tool", f'{tool["name"]} · {tool["status"]}'))
        if event.get("via"):
            rows.append(("Nguồn", event["via"]))
        if child.next:
            rows.append(("Node kế tiếp", " → ".join(child.next)))
        output = ""
        if name == "understand":
            intent = values.get("intent") or {}
            if child.next == ("confirm",) and (pending := values.get("pending")):
                rows.append(("Đề xuất", pending.get("describe", "")))
            if intent.get("masked"):
                rows.append(("Đầu vào đã che tên", intent["masked"]))
            result = {k: intent[k] for k in ("kind", "query", "change") if intent.get(k)}
            if result:
                data = json.dumps(result, indent=2, ensure_ascii=False)
                output = f'<div><h3>Intent sau kiểm tra</h3><pre>{escape(data)}</pre></div>'
        elif name == "validate":
            rejected = (values.get("selection") or {}).get("rejected") or []
            if rejected:
                rows.append(("Hệ thống chặn", "; ".join(r["reason"] for r in rejected)))
        elif name == "compare":
            comp = values.get("comparison")
            rows.append(("Mốc so sánh", stamp(comp) if comp else "Chưa có lượt trước để so sánh"))
        elif name == "scan":
            stats = values.get("stats") or {}
            rows.append(("Có vấn đề / phạm vi", f'{stats.get("tickets", "–")} / {stats.get("in_scope", "–")}'))
        elif name == "fetch":
            rows.append(("Ticket đã đọc", (values.get("coverage") or {}).get("got", "–")))
        elif name == "brief" and "kept" in event:
            rows.append(("Số ý được giữ", event["kept"]))
        elif name == "answer" and "calls" in event:
            rows.append(("Lượt đọc Chat", event["calls"]))
        if name in ("fetch", "scan") and (coverage := values.get("activity_coverage")):
            status = "Đủ" if coverage["complete"] else f'Thiếu ({coverage["error"]})'
            rows.extend([("Hoạt động", len(values.get("activity", []))),
                         ("Độ phủ hoạt động", f'{status} · {coverage["pages"]} trang · tới {coverage["oldest"] or "–"}')])
        fields = "".join(f"<dt>{escape(k)}</dt><dd>{escape(str(v))}</dd>" for k, v in rows)
        templates.append(f'<template id="trace-{escape(name)}"><div class="node-grid"><div><h3>Lần hoàn thành gần nhất trên nhánh này</h3>'
                         f'<dl>{fields}</dl></div>{output}</div></template>')
    return latest, "".join(templates)
