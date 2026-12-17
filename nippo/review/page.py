"""HTML of the Project review page. All text from Backlog, the model and the human is escaped here."""

from __future__ import annotations

import html
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

from nippo.agent import ModelConfigError, configured_model, provider_label
from nippo.review import config, rules
from nippo.review.cards import delta, flags, impact, key_link, remind_row
from nippo.review.cards import sends as _sends
from nippo.review.diagram import diagram
from nippo.review.graph import EDGE_LABELS, describe, masker, thread
from nippo.review.inspector import inspector, node_details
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
from nippo.trace import checkpoints
from nippo.web import graph_text

esc = html.escape
CHIPS_REVIEW = ["Ai đang trễ hạn nhiều nhất?", "Gom theo người", "Chỉ xét In Progress"]


def _flash(msg: str) -> str:
    from nippo.webrun import Err, Warn

    if isinstance(msg, Err):
        return f'<p class="flash err" role="alert">⚠ {esc(msg)}</p>'
    return f'<p class="flash{" warn" if isinstance(msg, Warn) else ""}" role="status">{esc(msg)}</p>'


def _hidden(**kv: Any) -> str:
    return "".join(f'<input type="hidden" name="{k}" value="{esc(str(v))}">' for k, v in kv.items())


_key = key_link


# A Google Chat thread link exactly as investigate.Thread.link writes it; ids are [A-Za-z0-9_-] only.
CHAT_LINK = re.compile(r"https://chat\.google\.com/room/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+(?![A-Za-z0-9_/-])")


def _linked(text: str, base: str | None) -> str:
    """Escaped text with ticket keys and chat thread links made clickable (strict patterns, never free text)."""
    from nippo.sources import ISSUE_KEY

    hits = sorted([*((m.start(), m.end(), "chat") for m in CHAT_LINK.finditer(text)),
                   *((m.start(), m.end(), "key") for m in ISSUE_KEY.finditer(text))])
    out, i = [], 0
    for start, end, kind in hits:
        if start < i:  # a key-like text inside a link already handled
            continue
        part = text[start:end]
        if kind == "key":
            link = _key(part, base)
        else:
            link = f'<a href="{esc(part)}" target="_blank" rel="noopener noreferrer" class="ext">mở thread ↗</a>'
        out += [esc(text[i:start]), link]
        i = end
    return "".join(out) + esc(text[i:])


def _start(rs: Any, token: str, open_: bool) -> str:
    if rs.busy():
        return ""
    declared = config.declared(rs.root)
    default = declared[0] if declared else ""
    readonly = " readonly" if rs.workshop else ""
    hint = ("PRJ · 120 ticket mẫu. Không kết nối dịch vụ bên ngoài." if rs.workshop
            else "Chỉ đọc Backlog. Không gửi gì cho tới khi bạn bấm 📤.")
    found = [] if rs.workshop else list(getattr(rs, "projects", []))
    if found:  # every project the M-HUB account can see, plus any declared one the list does not show
        names = dict(found) | {k: "" for k in declared if k not in dict(found)}
        opts = "".join(f'<option value="{esc(k)}"{" selected" if k == default else ""}>{esc(k)}{f" · {esc(n)}" if n else ""}</option>'
                       for k, n in names.items())
        field_ = f'<label>Dự án <select name="project" required>{opts}</select></label>'
    else:  # M-HUB list not there (yet, or it failed): type the key
        opts = "".join(f'<option value="{esc(p)}">' for p in declared)
        field_ = (f'<label>Dự án <input name="project"{readonly} list="projects" value="{esc(default)}" required '
                  f'pattern="[A-Za-z][A-Za-z0-9_]{{1,30}}" size="12" placeholder="VD: ABC"></label><datalist id="projects">{opts}</datalist>')
        if not rs.workshop:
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


def _stats(v: dict) -> str:
    s, c = v.get("stats") or {}, v.get("coverage") or {}
    if not s:
        return ""
    cover = "" if c.get("complete") else f'<p class="warn">⚠ Mới đọc {c.get("got")}/{c.get("want")} ticket: khóa phần nhắc.</p>'
    by = "".join(f'<span class="flag {k}">{esc(rules.RULES[k][0])} <b>{n}</b></span>'
                 for k, n in s["by_rule"].items() if n)
    tiles = [(s["open"], "chưa đóng", "", f'Ticket chưa đóng; cả dự án có {s["total"]}'),
             (s["in_scope"], "trong phạm vi", "", "Ticket thuộc trạng thái đang xét"),
             (s["tickets"], "có vấn đề", "hot" if s["tickets"] else "ok", f'{s["findings"]} vấn đề trên {s["tickets"]} ticket'),
             (s["nudgeable"], "có thể soạn", "", "Không giới hạn số lượt nhắc mỗi ngày" if s.get("sends_left") is None
              else f'Còn {s["sends_left"]} lượt nhắc trong 24 giờ')]
    kpis = "".join(f'<div class="kpi {cls}" title="{esc(tip)}"><b>{n}</b><span>{esc(t)}</span></div>' for n, t, cls, tip in tiles)
    return (f'<div class="kpis">{kpis}</div><div class="rulebar">{by}'
            f'{"<span class='flag unassigned'>Chưa giao <b>" + str(s["unassigned"]) + "</b></span>" if s["unassigned"] else ""}</div>'
            f'<p class="sub rulenote">Ticket {"/".join(rules.NOT_STARTED)} (chưa bắt đầu): chỉ xét trễ hạn.</p>{cover}'
            + (f'<p class="sub">{c["other"]} ticket ở trạng thái riêng của dự án nằm ngoài phạm vi; nói “Chỉ xét …” để thêm.</p>'
               if c.get("other") else "")
            + ('<p class="warn">⚠ Không ticket nào trong phạm vi '
               f'({esc(", ".join(v["filters"]["active_statuses"]))}). Nói “Chỉ xét …” để đổi.</p>'
               if s["open"] and not s["in_scope"] and v.get("filters") else ""))


def _brief(v: dict, m: rules.Masker, base: str | None, folded: bool = False) -> str:
    """The summary. Folded (closed <details>) under the work once an ended run has approvals: those come first then."""
    b = v.get("briefing") or {}
    if not b:
        return ""
    def point(p: dict) -> str:
        text = m.unmask(p["text_vi"])
        extra = [k for k in p.get("keys", []) if k not in text]
        return f"<li>{_linked(text, base)}" + (f' <small>({_linked(", ".join(extra), base)})</small>' if extra else "") + "</li>"
    pts = "".join(point(p) for p in b.get("points", []))
    head = esc(m.unmask(b.get("headline_vi", "")))
    body = (f'<p><b>{head}</b></p>' if head and not folded else "") + (f"<ul>{pts}</ul>" if pts else "")
    h2 = f'<h2 title="Viết bởi: {esc(b.get("via", ""))}">Tóm tắt</h2>'
    if folded:
        return f'<details class="brief brief-fold"><summary>{h2}<span class="sub">{head}</span></summary>{body}</details>'
    return f'<section class="brief">{h2}{body}</section>'



def _filters(v: dict, m: rules.Masker, cfg: config.ProjectCfg) -> str:
    f = v.get("filters")
    if not f:
        return ""
    base = rules.default_filters(cfg)
    diff = {k: f[k] for k in ("exclude_people", "exclude_keys", "exclude_types") if f[k]}
    for k in ("active_statuses", "enabled_rules", "group_by"):
        if f[k] != base[k]:
            diff[k] = f[k]
    text = f" · {describe(diff, m)}" if diff else ""
    return (f'<span class="sub" title="Lần đổi phạm vi thứ {v.get("analysis_revision", 1)}">Phạm vi: '
            f'{esc(", ".join(f["active_statuses"]))}{esc(text)}</span>')


def _ticket_title(r: dict) -> str:
    est = "—" if r["estimate"] is None else f'{r["estimate"]:g}h'
    detail = (f'bắt đầu {r["start"] or "—"} · hạn {r["due"] or "—"} · estimate {est} · loại {r["type"]}'
              + (f' · milestone {r["milestone"]}' if r["milestone"] else ""))
    return (f'<details class="ticket"><summary><span class="ticket-title">{esc(r["title"])}</span></summary>'
            f'<small>{esc(detail)}</small></details>')


def _row(r: dict, m: rules.Masker, base: str | None, remind: Callable[[dict], str] | None) -> str:
    """One finding, one row; with `remind` (the run waits at `review`) the Nhắc cell holds the ✉ Nhắc button that opens
    the ticket's comment dialog, or what happened to the comment this run already sent."""
    n = r["nudge"]
    chip = remind(r) if remind else ""
    cls = {"ok": "ok", "cooldown": "cool", "unassigned": "none"}.get(n["code"], "lock")
    short = {"ok": "Nhắc được", "unassigned": "Chưa giao"}.get(n["code"], "")
    nudge = chip or (f'<span class="nudge {cls}" title="{esc(n["text"])}">{esc(short or _short_nudge(n["text"]))}</span>')
    st = "prog" if r["status"] == "In Progress" else ""
    tags = [*r["flags"], "unassigned" if r["assignee_id"] is None else "", "ready" if r.get("ready") else ""]
    return (f'<tr data-flags="{esc(" ".join(tags))}"><td class="key">{_key(r["key"], base)}</td><td>{_ticket_title(r)}</td>'
            f'<td class="who">{esc(m.label(r["assignee_id"]))}</td>'
            f'<td class="st"><span class="status {st}">{esc(r["status"])}</span></td><td>{flags(r)}</td><td>{nudge}</td></tr>')


def _quota(v: dict, cfg: config.ProjectCfg) -> str:
    """Above the table: how many reminders the 24 h limits still allow."""
    stats = v.get("stats") or {}
    left = stats.get("sends_left")
    if not stats:
        return ""
    per = f' · tối đa {cfg.limits.person_per_day}/người' if cfg.limits.person_per_day else ""
    quota = f"Còn <b>{left}</b> lượt nhắc trong 24 giờ" if isinstance(left, int) else "Không giới hạn theo dự án"
    return (f'<span class="quota sub" id="quota" role="status">{quota}{per}</span>'
            f'<span class="eligible" title="Đã xét cấu hình gửi và hạn mức. Kiểm tra lại từng ticket trước khi gửi.">'
            f'<b>{stats.get("ready", 0)}</b> ticket được phép gửi</span>'
            '<div class="quick-filter" hidden><label>Lọc bảng <select id="filter-issues"></select></label>'
            '<output id="filter-count" aria-live="polite"></output></div>')


def _short_nudge(text: str) -> str:
    """'Cooldown còn 5 ngày (đã nhắc 2 ngày trước)' → 'Chờ 5 ngày'; the full sentence stays in the tooltip."""

    m = re.search(r"còn (\d+) ngày", text)
    return f"Chờ {m.group(1)} ngày" if m else text


def _table(v: dict, m: rules.Masker, base: str | None, remind: Callable[[dict], str] | None = None) -> str:
    rows = v.get("findings") or []
    if not rows:
        return '<p>Không có ticket nào vi phạm luật trong phạm vi hiện tại.</p>' if v.get("stats") else ""
    head = "<th>Ticket</th><th>Tiêu đề</th><th>Người</th><th>Trạng thái</th><th>Vấn đề</th><th>Nhắc</th>"
    if (v.get("filters") or {}).get("group_by") == "person":
        groups: dict[str, list[dict]] = {}
        for r in rows:
            groups.setdefault(m.label(r["assignee_id"]), []).append(r)
        body = "".join(f'<tr class="grp"><th colspan="6">{esc(who)} · {len(rs)} ticket</th></tr>'
                       + "".join(_row(r, m, base, remind) for r in rs)
                       for who, rs in sorted(groups.items(), key=lambda g: -len(g[1])))
    else:
        body = "".join(_row(r, m, base, remind) for r in rows)
    return f'<div class="scroll"><table class="findings"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _others(v: dict, snap: dict, m: rules.Masker, base: str | None) -> str:
    if not snap or not v.get("filters"):
        return ""
    keys = {r["key"] for r in v.get("findings") or []}
    rest = [it for it in snap["issues"] if it["key"] not in keys and rules.in_scope(it, v["filters"])]
    if not rest:
        return ""
    rows = "".join(f'<tr><td>{_key(i["key"], base)}</td><td>{_ticket_title(i)}</td><td>{esc(m.label(i["assignee_id"]))}</td>'
                   f'<td>{esc(i["status"])}</td></tr>' for i in rest)
    return (f'<details class="others"><summary>{len(rest)} ticket trong phạm vi không có vấn đề</summary><div class="scroll"><table>'
            f"<tr><th>Ticket</th><th>Tiêu đề</th><th>Người</th><th>Trạng thái</th></tr>{rows}</table></div></details>")


def _audit(v: dict) -> str:
    a = v.get("audit") or {}
    if not a:
        return ""
    def items(kind: str) -> str:
        out = []
        for e in a.get(kind, []):
            if kind == "model":
                out.append(f'<li><code>{esc(e["node"])}</code> · {esc(e["at"])} · qua <b>{esc(e.get("via", ""))}</b>'
                           f'<details><summary>vào / ra</summary><p class="sub">Vào: {esc(str(e.get("input", "")))}</p>'
                           f'<pre>{esc(json.dumps(e.get("output"), ensure_ascii=False, indent=1))}</pre></details></li>')
            else:
                out.append(f'<li><code>{esc(e.get("node", ""))}</code> · {esc(e["at"])} · {esc(e.get("text", ""))}</li>')
        return "<ol>" + "".join(out) + "</ol>" if out else "<p class='sub'>(chưa có)</p>"
    return ('<details class="audit"><summary><h2>Ai quyết định gì</h2></summary><div class="cols">'
            '<div><h3>🤖 Model</h3><p class="sub">understand đọc yêu cầu, brief tóm tắt ticket. Khi có tin Chat, '
            f'investigate tạo Digest (xem mục Code, node answer). Code soạn mẫu comment.</p>{items("model")}</div>'
            f'<div><h3>⚙ Code</h3><p class="sub">Sự thật, người được nhắc, giới hạn.</p>{items("code")}</div>'
            f'<div><h3>👤 Người</h3><p class="sub">Xác nhận, duyệt, gửi.</p>{items("human")}</div></div></details>')


NO_RUN_CHAT = ('<section class="chat"><h2>💬 Nói với agent</h2><div class="scrollbox"><p>Bấm <b>▶ Chạy review</b> '
               '(khoảng 15–30 giây), rồi hỏi, đổi phạm vi hoặc nhờ soạn comment ở đây.</p></div></section>')


WORKSHOP_INTRO = (
    '<section class="chat"><h2>Workshop · LangChain &amp; LangGraph</h2><div class="scrollbox">'
    '<div class="guide"><b>Từ 120 ticket đến một quyết định</b>'
    '<p>Bấm <strong>Chạy review</strong>. Theo dõi cách agent đọc Backlog mẫu, tìm ticket trễ hạn và chờ bạn quyết định.</p>'
    '<ol><li><b>LangChain</b> chạy tool chỉ đọc và kiểm tra đầu ra Brief, Intent, Digest.</li>'
    '<li><b>LangGraph</b> lưu từng bước vào SQLite. Bạn có thể duyệt, từ chối hoặc quay lại một checkpoint.</li></ol>'
    '<p class="sub">Model trả lời theo kịch bản. Mọi thao tác gửi đều được mô phỏng trên máy này.</p></div></div></section>'
)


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
          note: str = "", workshop: bool = False) -> str:
    msgs = []
    for c in v.get("conversation") or []:
        it = c.get("intent")
        extra = ""
        if it:
            shown = {k: it[k] for k in ("kind", "understood_vi", "query", "change", "tone", "lang", "names") if it.get(k)}
            extra = (f'<details class="intent"><summary title="Structured output của node understand">🧩 {esc(_intent_label(it))} '
                     f'<i>({esc(it.get("via", ""))})</i></summary><p class="sub">Đầu vào understand: {esc(it.get("masked", ""))}</p>'
                     f'<pre>{esc(json.dumps(shown, ensure_ascii=False, indent=1))}</pre></details>')
        text = CHAT_LINK.sub("(thread mô phỏng)", c["text"]) if workshop else c["text"]
        msgs.append(f'<li class="{esc(c["who"])}"><span class="who">{"Bạn" if c["who"] == "human" else "Agent"} · {esc(c["at"])}</span>'
                    f'<p>{_linked(text, base)}</p>{extra}</li>')  # code wrote names already; never re-unmask
    log = f'<ol class="log">{"".join(msgs)}</ol>' if msgs else '<p class="sub">Hỏi về ticket hoặc đổi phạm vi.</p>'
    if workshop and not msgs:
        log = ('<div class="guide"><b>Thử một vòng review</b><ol>'
               '<li>Hỏi ai trễ hạn nhiều nhất để xem Intent và kết quả Python tính.</li>'
               '<li>Chọn “Tình hình PRJ-27” để tìm bằng chứng trong Chat mẫu.</li>'
               '<li>Bỏ qua Bình, duyệt thay đổi rồi xem State diff.</li>'
               '<li>Quay lại điểm dừng trước để so sánh hai nhánh.</li></ol></div>')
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
        if workshop:
            chips = [chips[0], "Tình hình PRJ-27", "Bỏ qua Bình vì nghỉ phép, chỉ xét In Progress", "Gom theo người"]
        chip_html = "".join(f'<button type="submit" name="chip" value="{esc(c)}" class="chip" formnovalidate>{esc(c)}</button>' for c in chips)
        box = (f'<form method="post" action="/review/act" class="say">{form}{_hidden(action="say")}'
               + (f'<div class="chips">{chip_html}</div>' if chips else "")
               + '<textarea name="text" rows="2" maxlength="500" required placeholder="Hỏi hoặc ra lệnh, vd “Bỏ qua Bình vì nghỉ phép”"></textarea>'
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


COLS = (("ctx", "Bối cảnh: số liệu và tóm tắt"), ("work", "Việc cần làm: ticket, bản nháp, gửi"), ("chat", "Nói với agent"),
        ("graph", "Bên trong agent: đồ thị LangGraph, checkpoint, ai quyết định gì"))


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
    base = None if rs.workshop else config.backlog_url(rs.root)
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
    table = _table(v, m, base, remind if one else None)
    filters = _filters(v, m, cfg)
    n_find = len(v.get("findings") or [])
    head = (f'<div class="head"><h2>Ticket có vấn đề ({n_find})</h2>{filters}'
            f'{_quota(v, live) if live_review else ""}</div>')
    if table and v.get("findings"):
        table = f'<section class="tablecard">{head}{table}{"".join(dialogs)}</section>'
    if stage == "drafts":  # a run paused at the old drafts step: that step no longer exists
        table = ('<p class="warn">Lượt này dừng ở bước bản nháp của giao diện cũ (đã bỏ). Bấm ＋ Lượt mới: mỗi ticket có sẵn '
                 'ô comment và nút 📤.</p>' + table)
    rejected = (v.get("selection") or {}).get("rejected") or []
    rej = ("<p class='sub'>Không gửi: " + esc("; ".join(f'{r["key"]}: {r["reason"]}' for r in rejected)) + "</p>"
           if rejected and live_review else "")
    where = "Workshop ngoại tuyến · model mô phỏng" if rs.workshop else _reader()
    send = "Gửi thật bật: chỉ khi bạn bấm 📤." if rs.sender is not None else "Gửi thật tắt."
    if rs.workshop:
        send = "Chỉ mô phỏng gửi, không kết nối Backlog hay Google Chat."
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
    work = table
    # no send / reconcile forms while a job runs; while the run waits at `review` sent comments show in their ticket's
    # row, so only a send whose outcome is unknown gets a card here (it needs your check before anything else)
    sends = _sends(rs, v, live, token, run, base, only_unsure=live_review) if not busy else ""
    # an ended run (made before the one-press flow) with approvals: those come first, the summary folds under them
    focus = not live_review and bool(v.get("approvals"))
    # the summary sits in the context rail while the human reads
    body = f"{sends}{work}{_brief(v, m, base, folded=True)}" if focus else f"{work}{sends}"
    ctx = f"{_stats(v)}{'' if focus else _brief(v, m, base)}"
    note = ("⏳ Agent đang xử lý lần bấm vừa rồi; trang tự cập nhật khi xong." if busy else
            "Lượt dừng giữa chừng: bấm ▶ Chạy tiếp từ checkpoint bên trái." if resume else "")
    cps = checkpoints(chain, tid, where="mỗi lượt review một thread trong .checkpoints/review.sqlite (nhánh hiện tại)",
                      route=lambda _n, s: f'route={s.get("route")}' if s.get("route") else "") if chain else ""
    panels = inspector(chain, hist, diff, cps) if not busy else ""
    if not panels:
        inside += diff
    card = graph_card(graph, ran, nxt, "" if panels else cps, keep=busy, panels=panels, compact=compact)
    welcome = WORKSHOP_INTRO if rs.workshop else NO_RUN_CHAT
    main = _columns(ctx, f'{"" if run else _start(rs, token, True)}{resume}{banner}{rej}{body}{_others(v, snap, m, base)}',
                    _chat(v, "" if busy else stage, token, run, pid, m, base, note, rs.workshop) if run else welcome,
                    f"{inside}{card}{_audit(v)}{_policy(where, send)}", "busy" if busy else stage or ("done" if run else "new"))
    if panels:
        header += '<button type="button" class="inspect-link" hidden>LangGraph · LangChain ↗</button>'
    badge = '<span class="sandbox-tag">Workshop · mô phỏng</span>' if rs.workshop else ""
    mermaid = "" if compact else f'<script src="{_asset("mermaid.min.js")}"></script>'
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>{esc(title)}</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:,">
<link rel="stylesheet" href="{_asset("app.css")}"><link rel="stylesheet" id="rv-theme" href="{_asset("review.css")}"
 data-radar="{_asset("review.css")}" data-sketch="{_asset("review-sketch.css")}"><link rel="stylesheet" href="{_asset("cols.css")}">
<script src="{_asset("theme.js")}"></script></head><body class="rv">
<header class="top"><h1>Project review</h1>{badge}
{_run_picker(runs, run)}{_start(rs, token, False) if run else ""}<nav>{'' if rs.workshop else '<a href="/">日報</a>'}<a href="/review" class="on" aria-current="page">Project review</a></nav>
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
