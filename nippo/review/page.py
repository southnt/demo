"""HTML of the Project review page. All text from Backlog, the model and the human is escaped here."""

from __future__ import annotations

import html
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any

from nippo.agent import ModelConfigError, configured_model, provider_label
from nippo.review import config, daily, rules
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
from nippo.sources import ICT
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


def _stats(v: dict, issues: list[dict]) -> str:
    s, c = v.get("stats") or {}, v.get("coverage") or {}
    if not s:
        return ""

    def custom(it: dict) -> bool:
        if it.get("status_id") is None:
            return it["status"] not in rules.BUILTIN_STATUS.values()
        return it["status_id"] not in rules.BUILTIN_STATUS

    other = sum(custom(it)
                and it["status"] not in v["filters"]["active_statuses"] for it in issues)
    cover = "" if c.get("complete") else (
        f'<p class="warn">⚠ Mới đọc {esc(str(c.get("got")))}/{esc(str(c.get("want")))} ticket: khóa phần nhắc.</p>')
    tiles = [(s["open"], "chưa đóng", "", f'Ticket chưa đóng; cả dự án có {s["total"]}'),
             (s["in_scope"], "trong phạm vi", "", "Ticket thuộc trạng thái đang xét"),
             (s["tickets"], "có vấn đề", "hot" if s["tickets"] else "ok", f'{s["findings"]} vấn đề trên {s["tickets"]} ticket'),
             (s["nudgeable"], "có thể soạn", "", "Không giới hạn số lượt nhắc mỗi ngày" if s.get("sends_left") is None
              else f'Còn {s["sends_left"]} lượt nhắc trong 24 giờ')]
    ready = f'<small>{esc(str(s["ready"]))} được phép gửi</small>' if s.get("ready") is not None else ""
    kpis = "".join(f'<div class="kpi {cls}" title="{esc(tip)}"><b>{esc(str(n))}</b><span>{esc(t)}</span>'
                   f'{ready if i == 3 else ""}</div>' for i, (n, t, cls, tip) in enumerate(tiles))
    return (f'<div class="kpis">{kpis}</div>'
            f'<p class="sub rulenote">Ticket {"/".join(rules.NOT_STARTED)} (chưa bắt đầu): chỉ xét trễ hạn.</p>{cover}'
            + (f'<p class="sub">{other} ticket ở trạng thái riêng của dự án nằm ngoài phạm vi; nói “Chỉ xét …” để thêm.</p>'
               if other else "")
            + ('<p class="warn">⚠ Không ticket nào trong phạm vi '
               f'({esc(", ".join(v["filters"]["active_statuses"]))}). Nói “Chỉ xét …” để đổi.</p>'
               if s["open"] and not s["in_scope"] and v.get("filters") else ""))


def _brief(v: dict, m: rules.Masker, base: str | None, folded: bool = False) -> str:
    """Keep the brief below the conversation, folded for completed runs."""
    b = v.get("briefing") or {}
    if not b:
        return ""
    def point(p: dict) -> str:
        text = m.unmask(p["text_vi"])
        extra = [k for k in p.get("keys", []) if k not in text]
        return f"<li>{_linked(text, base)}" + (f' <small>({_linked(", ".join(extra), base)})</small>' if extra else "") + "</li>"
    pts = "".join(point(p) for p in b.get("points", []))
    head = esc(m.unmask(b.get("headline_vi", "")))
    points = f"<ul>{pts}</ul>" if pts else ""
    h2 = f'<h2 title="Viết bởi: {esc(b.get("via", ""))}">Tóm tắt</h2>'
    if folded:
        return f'<details class="brief brief-fold"><summary>{h2}<span class="sub">{head}</span></summary>{points}</details>'
    body = f'<p><b>{head}</b></p>' if head else ""
    if points:
        body += f'<details><summary>Xem nhận định</summary>{points}</details>'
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
    return (f'<span class="sub" title="Lần đổi phạm vi thứ {esc(str(v.get("analysis_revision", 1)))}">Phạm vi: '
            f'{esc(", ".join(f["active_statuses"]))}{esc(text)}</span>')


def _ticket_title(r: dict) -> str:
    est = "—" if r["estimate"] is None else f'{r["estimate"]:g}h'
    detail = (f'bắt đầu {r["start"] or "—"} · hạn {r["due"] or "—"} · estimate {est} · loại {r["type"]}'
              + (f' · milestone {r["milestone"]}' if r["milestone"] else ""))
    return (f'<details class="ticket"><summary><span class="ticket-title">{esc(r["title"])}</span></summary>'
            f'<small>{esc(detail)}</small></details>')


def _work_rows(v: dict, snap: dict) -> list[dict]:
    """Keep planner order, inserting scanner-only tickets after missing-field recommendations."""
    actions = {a["key"]: a for a in v.get("actions", [])}
    findings = {f["key"]: f for f in v.get("findings", [])}
    issues = {i["key"]: i for i in snap.get("issues", [])}
    windows = {key: group for group, keys in v.get("due_windows", {}).items() for key in keys}
    keys = list(actions)
    insert = next((i for i, k in enumerate(keys) if actions[k].get("priority", 5) > 5), len(keys))
    keys[insert:insert] = [k for k in findings if k not in actions]
    rows = []
    for key in keys:
        finding = findings.get(key)
        ticket = issues.get(key) or finding or actions[key]
        plan = actions.get(key, {})
        tags = []
        reason = plan.get("reason", "")
        if finding:
            tags = ["issue", *finding["flags"]]
            if finding.get("ready"):
                tags.append("ready")
            if "overdue" in tags and reason == f'Trễ {finding["detail"]["days_late"]} ngày':
                reason = ""
            if reason.startswith("Thiếu "):
                covered = {rules.RULES[k][0].removeprefix("Thiếu ") for k in finding["flags"]}
                missing = [x for x in reason.removeprefix("Thiếu ").split(", ") if x not in covered]
                reason = "Thiếu " + ", ".join(missing) if missing else ""
        if ticket["assignee_id"] is None:
            tags.append("unassigned")
        rows.append({"ticket": ticket, "finding": finding, "window": windows.get(key, ""), "tags": tags,
                     "reason": reason, "action": plan.get("action", "Kiểm tra và bổ sung thông tin")})
    return rows


def _nudge(r: dict, remind: Callable[[dict], str] | None) -> str:
    n = r["nudge"]
    chip = remind(r) if remind else ""
    cls = {"ok": "ok", "cooldown": "cool", "unassigned": "none"}.get(n["code"], "lock")
    short = {"ok": "Nhắc được", "unassigned": "Chưa giao"}.get(n["code"], "")
    return chip or (f'<span class="nudge {cls}" title="{esc(n["text"])}">{esc(short or _short_nudge(n["text"]))}</span>')


def _work_row(row: dict, m: rules.Masker, base: str | None, remind: Callable[[dict], str] | None) -> str:
    ticket, finding = row["ticket"], row["finding"]
    key = ticket["key"]
    status = ticket.get("status", "")
    style = "prog" if status == "In Progress" else ""
    badge = f'<span class="status {style}">{esc(status)}</span>' if status else ""
    title = _ticket_title(ticket) if "estimate" in ticket else esc(ticket["title"])
    reason = f'<div>{esc(row["reason"])}</div>' if row["reason"] else ""
    nudge = ""
    if finding:
        reason += flags(finding)
        nudge = _nudge(finding, remind)
    who = "Chưa giao" if ticket["assignee_id"] is None else m.label(ticket["assignee_id"])
    return (f'<tr id="act-{esc(key)}" data-window="{esc(row["window"])}" data-flags="{esc(" ".join(row["tags"]))}">'
            f'<td class="subject">{title}<div class="meta">{key_link(key, base)}{badge}</div></td>'
            f'<td class="who">{esc(who)}</td><td class="reason">{reason}</td>'
            f'<td class="next"><div>{esc(row["action"])}</div>{nudge}</td></tr>')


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
            f'<b>{esc(str(stats.get("ready", 0)))}</b> ticket được phép gửi</span>')


def _short_nudge(text: str) -> str:
    """'Cooldown còn 5 ngày (đã nhắc 2 ngày trước)' → 'Chờ 5 ngày'; the full sentence stays in the tooltip."""

    m = re.search(r"còn (\d+) ngày", text)
    return f"Chờ {m.group(1)} ngày" if m else text


def _evidence(evidence: dict[str, list[dict]], base: str | None, prefix: str) -> str:
    """Show individual edits, including resolutions superseded by a reopening."""
    rows = []
    for key, changes in evidence.items():
        link = key_link(key, base) if key else "—"
        for index, item in enumerate(changes):
            anchor = f' id="{prefix}{esc(key)}"' if key and not index else ""
            at = datetime.fromisoformat(item["time"])
            rows.append(f'<li{anchor}><time>{at:%d/%m %H:%M:%S}</time> · {esc(item["actor"] or "—")} · '
                        f'{link} {esc(item["title"])} · {esc(item["text"])}</li>')
    return f'<details><summary>Xem bằng chứng</summary><ul>{"".join(rows)}</ul></details>'


def _daily_window(result: dict, bounds: tuple[datetime, datetime], coverage: dict, base: str | None,
                  panel: str, prefix: str) -> str:
    start, end = bounds
    complete = daily.covered(coverage, start)
    badge = "✓ Đủ hoạt động"
    if not complete:
        oldest = coverage.get("oldest")
        badge = (f"⚠ Chỉ đọc được tới {datetime.fromisoformat(oldest):%d/%m %H:%M:%S}"
                 if oldest else "⚠ Chưa đọc được hoạt động")
    interval = (f'<div class="sub">{start:%d/%m/%Y %H:%M:%S} – {end:%d/%m/%Y %H:%M:%S} ICT '
                f'<strong class="{"ok" if complete else "warn"}">{badge}</strong></div>')
    evidence = result["evidence"]
    if not evidence:
        message = ("Chưa có hoạt động trong khoảng này. Thử chọn 7 ngày." if complete else
                   "Chưa đủ dữ liệu để xác định hoạt động trong khoảng này.")
        return interval + f'<p>{message}</p>' + panel
    labels = {"done": "✓ Xử lý/đóng", "started": "→ Bắt đầu", "due_changed": "↗ Đổi hạn",
              "reopened": "↺ Mở lại", "created": "＋ Tạo mới"}
    counts = result["counts"]
    metrics = {"touched": "ticket có hoạt động", "done": "Đã xử lý / đóng", "started": "Bắt đầu",
               "due_changed": "Thay đổi hạn", "reopened": "Mở lại", "created": "Tạo mới"}
    headline = "".join(f'<span class="zero"><b>0</b> {label}</span>' if not counts[k] else
                       f'<span><b>{esc(str(counts[k]))}</b> {label}</span>' for k, label in metrics.items())
    if not complete:
        headline = "<strong>Trong phần đã đọc</strong>" + headline
    rows = []
    for category, label in labels.items():
        links = []
        for key in result["tickets"][category]:
            link = key_link(key, base)
            if category == "due_changed":
                dates = [esc(e["text"]) for e in evidence[key] if e["category"] == category]
                link += " " + ", ".join(dates)
            links.append(f"<span>{link}</span>")
        if links:
            rows.append(f'<dt>{label}</dt><dd>{" ".join(links)}</dd>')
    if result["custom"]:
        groups = [esc(name) + " · " + ", ".join(key_link(key, base) for key in keys)
                  for name, keys in result["custom"].items()]
        rows.append(f'<dt>⇢ Chuyển trạng thái tùy chỉnh</dt><dd>{"<br>".join(groups)}</dd>')
    return (interval + f'<div class="daily-counts">{headline}</div>{panel}'
            f'<div class="daily-details"><details><summary>Chi tiết hoạt động ({esc(str(counts["touched"]))})</summary>'
            f'<dl>{"".join(rows)}</dl></details><details><summary>Cách đếm</summary>'
            '<p class="sub">Mỗi ticket tính một lần trong từng nhóm; một ticket có thể thuộc nhiều nhóm. '
            'Đã xử lý / đóng = Resolved hoặc Closed, không tính ticket bị mở lại sau đó.</p>'
            '</details>' + _evidence(evidence, base, prefix) + '</div>')


def _action_keys(line: dict) -> list[str]:
    # Follow-ups always cite only actions. Other lines may cite both sources.
    return line["keys"] if line["kind"] == "follow_up" else line.get("action_keys", [])


def _daily_summary(summary: dict, base: str | None, fallback: bool, partial: bool) -> str:
    """Render escaped text and links derived solely from the verified snapshot."""
    label = "AI" if summary["source"] == "ai" else "Tự động"
    if fallback:
        label = "AI không trả lời được — bản tóm tắt tự động"
    if partial:
        label += " · Dựa trên phần dữ liệu đã đọc"
    rows = []
    for line in summary["lines"]:
        links = []
        for key in line["keys"]:
            parts = [key_link(key, base)]
            if line["kind"] != "follow_up" and key in line.get("event_keys", line["keys"]):
                parts.append(f'<a href="#ev-{esc(key)}">bằng chứng</a>')
            if key in _action_keys(line):
                parts.append(f'<a href="#act-{esc(key)}">lý do hiện tại</a>')
            links.append(" ".join(parts))
        lead = "<strong>Việc cần làm hiện tại</strong> · " if line["kind"] == "follow_up" else ""
        rows.append(f'<li>{lead}{esc(line["text"])} {" · ".join(links)}</li>')
    return (f'<div class="daily-summary"><h3>Tóm tắt ngày · <strong>{esc(label)}</strong></h3>'
            f'<ul>{"".join(rows)}</ul></div>')


def _daily(snap: dict, base: str | None, state: dict | None = None, form: str = "",
           cached: dict | None = None) -> str:
    """Pre-render all intervals from one verified snapshot, independent of review filters."""
    if not (coverage := snap.get("activity_coverage")):
        return ""
    as_of = datetime.fromisoformat(snap["fetched_at"]).astimezone(ICT)
    names = daily.status_names(snap["issues"])
    state = state or {}
    summary = state.get("daily_summary", {})
    selected = summary.get("window", "24h")
    views = []
    actions = state.get("actions", [])
    for window, label in daily.WINDOWS.items():
        bounds = daily.window_bounds(as_of, window)
        result = daily.aggregate(snap.get("activity", []), bounds, names)
        checked = " checked" if window == selected else ""
        prefix = "ev-" if checked else f"ev-{window}-"
        digest = None
        if (summary and checked) or (cached and cached.get("window") == window):
            payload = daily.summary_input(snap, window, actions, masker(snap))
            digest = daily.summary_hash(payload)
        panel = ""
        if digest and checked and summary.get("hash") == digest:
            failed = (summary["source"] == "template" and result["counts"]["touched"] > 0
                      and (not cached or cached.get("hash") == digest))
            panel = _daily_summary(summary, base, failed, "partial" in payload["coverage"].values())
        if form:
            saved = cached is not None and digest and cached.get("hash") == digest
            note = "Tối đa một lần gọi AI mỗi lượt review."
            if cached is not None:
                note = ("Đã dùng lượt AI. Xem lại kết quả đã lưu." if saved else
                        "Đã dùng lượt AI. Khoảng này dùng bản tự động.")
            panel += (f'<div class="daily-submit"><button class="{"cached" if saved else "go"}">✨ Tóm tắt ngày</button>'
                      f'<small>{esc(note)}</small></div>')
        views.append(f'<input type="radio" name="window" id="daily-{window}"{checked} value="{window}">'
                     f'<label for="daily-{window}">{label}</label>'
                     f'<div>{_daily_window(result, bounds, coverage, base, panel, prefix)}</div>')
    opening = f'<form method="post" action="/review/act">{form}' if form else ""
    closing = "</form>" if form else ""
    return ('<section class="tablecard daily"><div class="daily-head"><h2>Nhật ký dự án · Toàn dự án</h2>'
            f'<p class="sub">Dữ liệu lúc {as_of:%H:%M} ICT · bấm ＋ Lượt mới để cập nhật</p></div>'
            f'{opening}<div class="daily-views" role="group" aria-label="Khoảng thời gian">'
            f'{"".join(views)}</div>{closing}</section>')


def _deadlines(windows: dict[str, list[str]]) -> str:
    """Count tickets across the current scope, independently of the historical activity window."""
    labels = {"overdue": "Trễ hạn", "today": "Hôm nay", "tomorrow": "Ngày mai", "upcoming": "Trong 2–7 ngày tới"}
    if not any(windows.values()):
        return '<p class="sub">Không có ticket trễ hạn hoặc đến hạn trong 7 ngày tới.</p>'
    chips = ['<input type="radio" id="due-all" name="deadline" value="all" checked><label for="due-all">Tất cả</label>']
    for key, label in labels.items():
        muted = ' class="zero"' if not windows[key] else ""
        chips.append(f'<input type="radio" id="due-{key}" name="deadline" value="{key}">'
                     f'<label for="due-{key}"{muted}>{len(windows[key])} {label}</label>')
    return ('<div class="deadline-chips" role="group" aria-label="Hạn xử lý" title="Chọn một nhóm để lọc danh sách việc.">'
            '<strong>Hạn xử lý</strong>' + "".join(chips) + '</div>')


def _quick_filters(rows: list[dict]) -> str:
    counts = Counter(tag for row in rows for tag in row["tags"])
    labels = {"": "Tất cả", "issue": "Có vấn đề", "ready": "Được phép gửi", "unassigned": "Chưa giao",
              **{k: rule[0] for k, rule in rules.RULES.items()}}
    buttons = []
    for key, label in labels.items():
        count = f" {counts[key]}" if key else ""
        buttons.append(f'<button type="button" data-rule="{key}" aria-pressed="false">{label}{count}</button>')
    return ('<div class="quick-filter" role="group" aria-label="Lọc nhanh" hidden><strong>Lọc nhanh</strong>'
            + "".join(buttons) + '</div><div class="filter-result" hidden><output id="filter-count"></output>'
            '<button type="button" class="reset-filter">Bỏ lọc</button></div>')


def _actions(v: dict, m: rules.Masker, base: str | None, snap: dict | None = None,
             remind: Callable[[dict], str] | None = None, scope: str = "", quota: str = "") -> str:
    rows = _work_rows(v, snap or {})
    if not rows and "actions" not in v and not v.get("stats"):
        return ""
    n = len(v.get("findings", []))
    scope_label = f"{scope} · " if scope else ""
    head = (f'<section class="tablecard actions"><h2>Việc cần làm ({len(rows)})</h2>'
            f'<div class="sub">Theo bộ lọc · {scope_label}{n} ticket có vấn đề</div>')
    if not rows:
        return head + '<p>Không có việc cần xử lý trong phạm vi hiện tại.</p></section>'
    if not n:
        head += '<p class="sub">Không có ticket vi phạm quy tắc trong phạm vi hiện tại.</p>'
    if v.get("due_windows"):
        head += _deadlines(v["due_windows"])
    head += _quick_filters(rows)
    if quota:
        head += f'<div class="limits">{quota}</div>'
    grouped = v.get("filters", {}).get("group_by") == "person"
    groups: dict[int | None, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["ticket"]["assignee_id"] if grouped else None, []).append(row)
    body = []
    for owner, items in groups.items():
        label = ""
        if grouped:
            who = esc(m.label(owner)) if owner is not None else "Chưa giao"
            label = (f'<tr class="grp"><th colspan="4" scope="rowgroup">{who}'
                     f'<span class="group-count"> · <b>{len(items)}</b> ticket</span></th></tr>')
        content = "".join(_work_row(row, m, base, remind) for row in items)
        body.append(f'<tbody>{label}{content}</tbody>')
    return (head + '<div class="action-list"><table class="tasks"><thead><tr><th class="subject">Ticket</th>'
            '<th class="who">Phụ trách</th><th class="reason">Lý do</th><th class="next">Hành động</th></tr></thead>'
            f'{"".join(body)}</table></div><button type="button" class="more-work" hidden></button>'
            '<p class="action-empty" hidden>Không có ticket khớp bộ lọc này.</p></section>')


def _others(v: dict, snap: dict, m: rules.Masker, base: str | None) -> str:
    if not snap or not v.get("filters"):
        return ""
    keys = {r["key"] for field in ("actions", "findings") for r in v.get(field, [])}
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
            f'investigate tạo Digest. Nút Tóm tắt ngày gọi DailySummary qua answer. Code soạn mẫu comment.</p>{items("model")}</div>'
            f'<div><h3>⚙ Code</h3><p class="sub">Sự thật, người được nhắc, giới hạn.</p>{items("code")}</div>'
            f'<div><h3>👤 Người</h3><p class="sub">Xác nhận, duyệt, gửi.</p>{items("human")}</div></div></details>')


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

    table = _actions(v, m, base, snap, remind if one else None, _filters(v, m, cfg),
                     _quota(v, live) if live_review else "") + "".join(dialogs)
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
    ctx += _daily(snap, base, v, form, cached)
    # no send / reconcile forms while a job runs; while the run waits at `review` sent comments show in their ticket's
    # row, so only a send whose outcome is unknown gets a card here (it needs your check before anything else)
    sends = _sends(rs, v, live, token, run, base, only_unsure=live_review) if not busy else ""
    body = sends + table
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
