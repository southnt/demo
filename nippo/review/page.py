"""HTML of the Project review page. All text from Backlog, the model and the human is escaped here."""

from __future__ import annotations

import html
import json
import time
from collections import Counter
from typing import Any

from nippo.agent import ModelConfigError, configured_model, provider_label
from nippo.review import (
    chat_mine_view,
    config,
    planning_view,
    review_view,
    rules,
)
from nippo.review.cards import delta, impact, remind_row
from nippo.review.cards import sends as _sends
from nippo.review.diagram import diagram
from nippo.review.graph import EDGE_LABELS, masker, thread
from nippo.review.inspector import inspector, node_details
from nippo.review.journal import _daily
from nippo.review.ledger import COUNTED
from nippo.review.lgview import (
    branch,
    diff_panel,
    graph_card,
    rewind_form,
    run_header,
    run_identity,
)
from nippo.review.lgview import progress as branch_progress
from nippo.review.source import SourceError, load_snapshot
from nippo.review.work_view import (
    _actions,
    _audit,
    _brief,
    _filters,
    _linked,
    _others,
    _quota,
    _stats,
    _ticket_title,
    _work_rows,
)
from nippo.trace import checkpoints
from nippo.web import graph_text

__all__ = ["_ticket_title", "_work_rows", "page"]

esc = html.escape
CHIPS_REVIEW = ["Ai đang trễ hạn nhiều nhất?", "Gom theo người", "Chỉ xét In Progress"]


def _flash(msg: str) -> str:
    from nippo.webrun import Err, Warn

    if isinstance(msg, Err):
        return f'<p class="flash err" role="alert">⚠ {esc(msg)}</p>'
    return f'<p class="flash{" warn" if isinstance(msg, Warn) else ""}" role="status">{esc(msg)}</p>'


def _hidden(**kv: Any) -> str:
    return "".join(f'<input type="hidden" name="{k}" value="{esc(str(v))}">' for k, v in kv.items())


def _start(rs: Any, token: str, open_: bool) -> str:
    if rs.busy():
        return ""
    declared = config.declared(rs.root)
    default = declared[0] if declared else ""
    hint = "Chỉ đọc Backlog. Không gửi gì cho tới khi bạn bấm 📤."
    found = list(getattr(rs, "projects", []))
    if found:  # every project the M-HUB account can see, plus any declared one the list does not show
        names = dict(found) | {k: "" for k in declared if k not in dict(found)}
        opts = "".join(f'<option value="{esc(k)}"{" selected" if k == default else ""}>{esc(k)}{f" · {esc(n)}" if n else ""}</option>'
                       for k, n in names.items())
        field_ = f'<label>Dự án <select name="project" required>{opts}</select></label>'
    else:  # M-HUB list not there (yet, or it failed): type the key
        opts = "".join(f'<option value="{esc(p)}">' for p in declared)
        field_ = (f'<label>Dự án <input name="project" list="projects" value="{esc(default)}" required '
                  f'pattern="[A-Za-z][A-Za-z0-9_]{{1,30}}" size="12" placeholder="VD: ABC"></label><datalist id="projects">{opts}</datalist>')
        hint += " Danh sách dự án từ M-HUB chưa có: tải lại trang sau vài giây, hoặc gõ mã dự án."
    form = (f'<form method="post" action="/review/act" class="start">{_hidden(token=token, action="start")}'
            f'{field_} <button class="go">▶ Chạy review</button><small>{hint}</small></form>')
    return form if open_ else f'<details class="start new"><summary>＋ Lượt mới</summary>{form}</details>'


def _job(j: dict) -> str:
    """The progress line app.js polls; it reloads the page when the job is over. Built from the same snapshot of the job
    as the page's busy state: a job ending while the page renders must still leave the poller on a busy page."""
    if not j.get("running"):
        return ""
    return (f'<p class="flash" id="job" data-status="/review/status" data-day="">⏳ <span class="step" role="status">'
            f'{esc(j["step"])}</span> · <span class="el">đang chạy…</span><small class="slow" hidden>Bước này chưa đổi sau 2 phút: '
            "M-HUB hoặc model có thể đang chậm. Xem terminal.</small></p>")


def _availability(rs: Any, v: dict, live: config.ProjectCfg, can_act: bool) -> dict:
    """Project the live ledger onto a copy. Rewinding the graph never rewinds actual deliveries."""
    if not v.get("stats"):
        return v
    now = time.time()
    history = rs.ledger.history(v["project"], now - max(1, live.limits.ticket_days) * rules.DAY)
    sent = {a["key"] for a in v.get("approvals", []) if rs.ledger.get(a["approval_id"]).get("state") in COUNTED}
    lock = "" if v.get("coverage", {}).get("complete") else "chưa đọc đủ ticket"
    rows = []
    for row in v["findings"]:
        n = rules.nudge(row, history, live, now, lock)
        if row["key"] in sent:
            n = {"ok": False, "code": "recorded", "text": "Đã ghi nhận"}
        ready = can_act and n["ok"] and rs.sender is not None and not live.send_lock(row["key"])
        rows.append({**row, "nudge": n, "ready": ready})
    cap = live.limits.project_per_day
    used = sum(h["at"] >= now - rules.DAY for h in history)
    stats = {**v["stats"], "sends_left": max(0, cap - used) if cap else None,
             "nudgeable": sum(r["nudge"]["ok"] for r in rows), "ready": sum(r["ready"] for r in rows)}
    return {**v, "findings": rows, "stats": stats}


NO_RUN_CHAT = ('<section class="chat"><h2>💬 Nói với agent</h2><div class="scrollbox"><p>Bấm <b>▶ Chạy review</b> '
               '(khoảng 15–30 giây), rồi hỏi, đổi phạm vi hoặc nhờ soạn comment ở đây.</p></div></section>')


def _reader() -> str:
    try:
        return f"{provider_label()} · {configured_model() or 'mặc định của CLI'}"
    except ModelConfigError:
        return "Cấu hình nhà cung cấp không hợp lệ"


def _policy(where: str, send: str) -> str:
    """What the model sees and whether sending is on: once, in the technical row, not above the work."""
    return (f'<details class="policy"><summary>🔒 Model thấy gì · gửi</summary><p>Cấu hình hiện tại · <b>{esc(where)}</b></p>'
            '<p>Khi dùng model, agent không lấy mô tả hay comment từ Backlog để đưa vào model.</p>'
            '<div class="scroll"><table><thead><tr><th>Bước</th><th>Dữ liệu đưa vào model</th><th>Code xử lý</th></tr></thead><tbody>'
            '<tr><th>understand</th><td>Câu hỏi, bộ lọc, mã ticket và hội thoại gần đây, bỏ qua câu trả lời từ Chat. '
            'Tên nhận diện được đổi thành P1/P2…</td><td>Kiểm tra Intent, người, mã ticket và trạng thái.</td></tr>'
            '<tr><th>brief</th><td>Số liệu, vi phạm, mã, tiêu đề, loại, trạng thái, ngày, estimate, milestone và người dạng P1/P2…</td>'
            '<td>Tính số liệu, kiểm tra mã ticket và chữ số trong bản tóm tắt.</td></tr>'
            '<tr><th>Tóm tắt ngày · DailySummary</th><td>Khi bấm nút, tối đa 30 ticket (mã, tiêu đề đã che tên, '
            'hoạt động, trạng thái), 5 việc cần làm, người dạng P1/P2, số liệu và độ phủ.</td>'
            '<td>Kiểm tra dẫn chứng, mã, ngày và số. Mỗi lượt review gọi tối đa một lần.</td></tr>'
            '<tr><th>investigate · Digest</th><td>Câu hỏi gốc và tin Google Chat đã làm sạch, gồm tên space, người gửi, '
            'thời gian và nội dung. Có thể chứa tên thật.</td><td>Tìm tin, giới hạn lượt gọi và kiểm tra mã trích dẫn.</td></tr>'
            '<tr><th>Comment</th><td>Không gọi model.</td><td>Code dùng <code>compose()</code> để dựng mẫu VI/JA, '
            'kiểm tra nội dung và người nhận khi bạn bấm 📤.</td></tr></tbody></table></div>'
            f'<p>Đổi phạm vi luôn hỏi lại. {esc(send)}</p></details>')


def _intent_label(it: dict) -> str:
    """'query · rank_people · overdue' — the structured output in one line; the JSON stays behind it."""
    parts = [it.get("kind", "")]
    q = it.get("query") or {}
    parts += [q.get("type"), q.get("rule"), q.get("key"), ", ".join(q.get("title_words") or []) or None]
    ch = {k: v for k, v in (it.get("change") or {}).items() if v}
    parts += list(ch)[:2]
    parts += [it.get("tone"), it.get("lang")]
    return " · ".join(str(x) for x in parts if x)


def _chat(v: dict, stage: str, token: str, run: str, pid: str, m: rules.Masker, base: str | None,
          note: str = "") -> str:
    msgs = []
    for c in v.get("conversation") or []:
        it = c.get("intent")
        extra = ""
        if it:
            shown = {k: it[k] for k in ("kind", "understood_vi", "query", "change", "tone", "lang", "names") if it.get(k)}
            extra = (f'<details class="intent"><summary title="Structured output của node understand">🧩 {esc(_intent_label(it))} '
                     f'<i>({esc(it.get("via", ""))})</i></summary><p class="sub">Đầu vào understand: {esc(it.get("masked", ""))}</p>'
                     f'<pre>{esc(json.dumps(shown, ensure_ascii=False, indent=1))}</pre></details>')
        msgs.append(f'<li class="{esc(c["who"])}"><span class="who">{"Bạn" if c["who"] == "human" else "Agent"} · {esc(c["at"])}</span>'
                    f'<p>{_linked(c["text"], base)}</p>{extra}</li>')  # code wrote names already; never re-unmask
    log = f'<ol class="log">{"".join(msgs)}</ol>' if msgs else '<p class="sub">Hỏi về ticket hoặc đổi phạm vi.</p>'
    form = _hidden(token=token, run=run, interrupt_id=pid)
    card = ""
    if stage == "confirm" and v.get("pending"):
        p = v["pending"]
        card = (f'<section class="ask confirm"><h3 title="interrupt() ở node confirm">⏸ Xác nhận đổi phạm vi</h3>'
                f'<p>{esc(p["describe"])}</p>{impact(p.get("preview") or {}, base) or delta(p["text"])}'
                '<p class="sub">Chưa đổi gì cho tới khi bạn bấm Áp dụng.</p>'
                f'<form method="post" action="/review/act" class="row">{form}<button name="action" value="yes" class="go">✓ Áp dụng phạm vi</button>'
                '<button name="action" value="no">Giữ phạm vi hiện tại</button></form></section>')
    box = ""
    if stage == "review":
        chips, rows = CHIPS_REVIEW, v.get("findings") or []
        if rows:
            chips = [*chips[:1], f"Vì sao {rows[0]['key']} bị đánh dấu?", *chips[1:]]
        chip_html = "".join(f'<button type="submit" name="chip" value="{esc(c)}" class="chip" formnovalidate>{esc(c)}</button>' for c in chips)
        box = (f'<form method="post" action="/review/act" class="say">{form}{_hidden(action="say")}'
               + (f'<div class="chips">{chip_html}</div>' if chips else "")
               + '<textarea name="text" rows="2" maxlength="500" required placeholder="Hỏi hoặc ra lệnh, vd “Chỉ xét In Progress”"></textarea>'
               '<div class="send-row"><p class="sub"></p>'
               '<button class="go" title="Enter: gửi · Shift+Enter: xuống dòng">Gửi ↵</button></div></form>')
    elif stage == "":
        box = f'<p class="sub" role="status">{esc(note or "Lượt này đã kết thúc. Muốn nói tiếp: chạy lượt review mới.")}</p>'
    dock = f'<div class="dock">{card}{box}</div>' if card or box else ""
    return f'<section class="chat"><h2>💬 Nói với agent</h2><div class="scrollbox">{log}</div>{dock}</section>'


def _asset(name: str) -> str:
    """/static/<name>?v=<hash>: app.css etc. are cached for an hour; a new version gets a new URL, no hard reload needed."""
    import hashlib

    from nippo.web import STATIC

    try:
        return f"/static/{name}?v={hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:8]}"
    except OSError:
        return f"/static/{name}"


def _run_picker(runs: list[str], cur: str) -> str:
    if not runs:
        return ""
    opts = "".join(f'<option value="{esc(r)}"{" selected" if r == cur else ""}>{esc(r)}</option>' for r in runs[:30])
    return (f'<form method="get" action="/review" class="pickrun"><label class="sub" for="run">Lượt</label>'
            f'<select id="run" name="run" aria-label="Chọn lượt review">{opts}</select><button>Mở</button></form>')


COLS = (("ctx", "Tổng quan & nhật ký"), ("work", "Việc cần làm"), ("chat", "Nói với agent"),
        ("graph", "Đồ thị & checkpoint"))


def _columns(ctx: str, work: str, chat: str, graph: str, stage: str) -> str:
    """Context | work | chat, then the graph row across the page. Each column is a keyboard stop (cols.js): Tab moves
    between columns while none is entered, Enter goes in, Esc comes out, F widens one. CSS (cols.css) places them;
    .left / .right stay for the themes' own rules."""
    extra = {"work": " left", "chat": " right"}
    inner = dict(zip(("ctx", "work", "chat", "graph"), (ctx, work, chat, graph)))
    cols = "".join(f'<div class="col col-{k}{extra.get(k, "")}" id="col-{k}" tabindex="-1" role="region" aria-label="{esc(label)}" '
                   f'data-n="{i}">{inner[k]}</div>' for i, (k, label) in enumerate(COLS, 1) if inner[k])
    return f'<main class="rv cols{"" if ctx else " noctx"}" id="cols" data-stage="{esc(stage)}">{cols}</main>'


def page(rs: Any, token: str, run: str, flash: str) -> str:
    from nippo.review.lgview import highlight, last_path
    from nippo.review.web import rewind_targets

    runs = rs.runs()
    job = dict(rs.job)  # one snapshot for the busy state and the progress line (the job thread may end meanwhile)
    # a run just started has no checkpoint yet: show it (busy, graph first), not the previous run or the empty start page
    run = run if run in runs or (run and job.get("running") and job.get("run") == run) else (runs[0] if runs else "")
    cfg_thread = thread(run) if run else None
    st = rs.app.get_state(cfg_thread) if run else None
    hist = list(rs.app.get_state_history(cfg_thread)) if run else []
    chain = branch(hist)  # after a ⏪ fork the history also holds the abandoned branch
    busy = bool(job.get("running")) and job.get("run") == run
    ran, nxt = branch_progress(chain) if chain and not (busy and job.get("kind") == "start") else (Counter(), ())
    v = st.values if st else {}
    pid = st.interrupts[0].id if st and st.interrupts else ""
    stage = st.interrupts[0].value.get("stage", "") if st and st.interrupts else ""
    try:
        snap = load_snapshot(v["snapshot"], v["snapshot_hash"]) if v.get("snapshot") else {}
    except (OSError, ValueError, SourceError) as exc:  # an edited snapshot must not hide the send / reconcile cards
        snap, flash = {}, flash or f"Không đọc được snapshot: {exc}"
    m = masker(snap) if snap else rules.Masker([])
    live = config.project(rs.root, v["project"]) if v.get("project") else config.ProjectCfg("")
    cfg = config.from_dict(v["scope"]) if v.get("scope") else live
    v = _availability(rs, v, live, stage == "review" and not busy)
    base = config.backlog_url(rs.root)
    resume = ""
    if st and st.next and not st.interrupts and not busy:
        resume = (f'<form method="post" action="/review/act" class="start">{_hidden(token=token, run=run, action="continue")}'
                  f'<button class="go">▶ Chạy tiếp từ checkpoint ({esc(", ".join(st.next))})</button>'
                  '<small>Server đã dừng giữa một bước; chạy tiếp đúng bước đó (có thể gọi lại model).</small></form>')
    lock = live.send_lock() if v else ""
    banner = (f'<p class="warn">🔒 Khóa gửi: {esc(lock)}. Vẫn review, hỏi và soạn được.</p>' if lock else
              f'<p class="sub">🔓 {esc(live.note)}</p>' if v and live.note else "")
    live_review = stage == "review" and not busy
    one = remind_row(rs, v, cfg, live, token, run, pid, base, m.label) if live_review else None
    dialogs: list[str] = []

    def remind(r: dict) -> str:  # the cell goes in the row; the dialog after the table (one per remindable ticket)
        cell, dlg = one(r) if one else ("", "")
        dialogs.append(dlg)
        return cell

    slip_panel, slipped = planning_view.slip_panel(snap, base)
    scan_form = _hidden(token=token, run=run, interrupt_id=pid, action="scan_chat") if live_review else ""
    mine = config.chat_mine(rs.root)
    if not run and not busy:
        scan_form = _hidden(token=token, action="scan_chat")
    dismiss = _hidden(token=token, run=run, action="chat_mine_dismiss") if not busy else ""
    mine_panel = chat_mine_view.panel(rs.root, mine, scan_form, dismiss)
    table = _actions(v, m, base, snap, remind if one else None, _filters(v, m, cfg),
                     _quota(v, live) if live_review else "", slipped) + "".join(dialogs)
    if stage == "drafts":  # a run paused at the old drafts step: that step no longer exists
        table = ('<p class="warn">Lượt này dừng ở bước bản nháp của giao diện cũ (đã bỏ). Bấm ＋ Lượt mới: mỗi ticket có sẵn '
                 'ô comment và nút 📤.</p>' + table)
    rejected = (v.get("selection") or {}).get("rejected") or []
    rej = ("<p class='sub'>Không gửi: " + esc("; ".join(f'{r["key"]}: {r["reason"]}' for r in rejected)) + "</p>"
           if rejected and live_review else "")
    where = _reader()
    send = "Gửi thật bật: chỉ khi bạn bấm 📤." if rs.sender is not None else "Gửi thật tắt."
    title = f"Project review · {run}" if run else "Project review"
    path = last_path(chain) if chain and not busy else []
    # the run never ends by itself any more (it waits at review); LangGraph still draws an edge to __end__: leave it out
    latest, templates = node_details(chain)
    compact = diagram(rs.app, ran, nxt, path, latest)
    graph = ""
    if not compact:
        lines = graph_text(rs.app, ran, nxt, EDGE_LABELS).splitlines()
        graph = highlight("\n".join(ln for ln in lines if "__end__" not in ln), path)
    tid = cfg_thread["configurable"]["thread_id"] if cfg_thread else ""
    targets = rewind_targets(rs, run, st) if st and not busy else []
    rewind = rewind_form(targets, chain, _hidden(token=token, run=run, interrupt_id=pid, action="rewind"))
    diff = diff_panel(chain, hist, m.label) if chain and not busy else ""
    pending = sum(1 for a in v.get("approvals") or [] if rs.ledger.get(a["approval_id"]).get("state") != "sent")
    header = run_header(chain, stage, busy, tid, hist=hist, pending=pending, rewind=rewind)
    inside = run_identity(chain, tid, forked=len(hist) - len(chain))  # checkpoint + State diff: the graph row
    form = _hidden(token=token, run=run, interrupt_id=pid, action="daily_summary") if live_review else ""
    cached = rs.ledger.cached_summary(run) if snap.get("activity_coverage") else None
    ctx = _stats(v, snap.get("issues", []))
    if ctx and table:
        ctx += '<nav class="shortcuts"><a href="#col-work">Việc cần làm ↓</a><a href="#col-chat">Hỏi agent ↓</a></nav>'
    ctx += _daily(snap, base, v, form, cached) + mine_panel + slip_panel
    # no send / reconcile forms while a job runs; while the run waits at `review` sent comments show in their ticket's
    # row, so only a send whose outcome is unknown gets a card here (it needs your check before anything else)
    sends = _sends(rs, v, live, token, run, base, only_unsure=live_review) if not busy else ""
    body = sends + table + planning_view.lanes(snap, v, cfg, m, base)
    body += review_view.panels(rs, snap, v, cfg, base, hist)
    brief = _brief(v, m, base, folded=not stage and not busy)
    note = ("⏳ Agent đang xử lý lần bấm vừa rồi; trang tự cập nhật khi xong." if busy else
            "Lượt dừng giữa chừng: bấm ▶ Chạy tiếp từ checkpoint trong Việc cần làm." if resume else "")
    cps = checkpoints(chain, tid, where="mỗi lượt review một thread trong .checkpoints/review.sqlite (nhánh hiện tại)",
                      route=lambda _n, s: f'route={s.get("route")}' if s.get("route") else "") if chain else ""
    panels = inspector(chain, hist, diff, cps) if not busy else ""
    if not panels:
        inside += diff
    card = graph_card(graph, ran, nxt, "" if panels else cps, keep=busy, panels=panels, compact=compact)
    main = _columns(ctx, f'{"" if run else _start(rs, token, True)}{resume}{banner}{rej}{body}{_others(v, snap, m, base)}',
                    _chat(v, "" if busy else stage, token, run, pid, m, base, note) + brief if run else NO_RUN_CHAT,
                    f"{inside}{card}{_audit(v)}{_policy(where, send)}", "busy" if busy else stage or ("done" if run else "new"))
    if panels:
        header += '<button type="button" class="inspect-link" hidden>LangGraph · LangChain ↗</button>'
    mermaid = "" if compact else f'<script src="{_asset("mermaid.min.js")}"></script>'
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>{esc(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<link rel="stylesheet" href="{_asset("app.css")}"><link rel="stylesheet" id="rv-theme" href="{_asset("review.css")}"
 data-radar="{_asset("review.css")}" data-sketch="{_asset("review-sketch.css")}"><link rel="stylesheet" href="{_asset("cols.css")}">
<script src="{_asset("theme.js")}"></script></head><body class="rv">
<header class="top"><h1>Project review</h1>
{_run_picker(runs, run)}{_start(rs, token, False) if run else ""}<nav><a href="/">日報</a><a href="/review" class="on" aria-current="page">Project review</a></nav>
<div class="mode-switch" role="group" aria-label="Bố cục" hidden>
<button type="button" id="manage-toggle" aria-pressed="true">Quản lý</button>
<button type="button" id="present-toggle" aria-pressed="false" title="Trình chiếu đồ thị và chat">Trình chiếu</button></div>
<button type="button" id="theme-toggle" class="theme" hidden>Giao diện</button></header>
{_flash(flash) if flash else ""}{_job(job)}{header}
{main}{templates}
<dialog id="viewer" aria-labelledby="viewer-title">
<header><h2 id="viewer-title"></h2><button type="button" aria-label="Đóng">×</button></header>
<div class="viewer-body"></div></dialog>{mermaid}<script src="{_asset("app.js")}"></script>
<script src="{_asset("cols.js")}"></script></body></html>"""
