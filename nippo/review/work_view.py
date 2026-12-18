"""Review ticket table, summaries and audit rendering."""
from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from html import escape as esc

from nippo.review import config, rules
from nippo.review.cards import flags, key_link
from nippo.review.graph import describe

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


def _work_row(row: dict, m: rules.Masker, base: str | None, remind: Callable[[dict], str] | None,
              slipped: bool = False) -> str:
    ticket, finding = row["ticket"], row["finding"]
    key = ticket["key"]
    status = ticket.get("status", "")
    style = "prog" if status == "In Progress" else ""
    badge = f'<span class="status {style}">{esc(status)}</span>' if status else ""
    if slipped:
        badge += f'<a class="slip-badge" href="#ev-slip-{esc(key)}">Dời hạn</a>'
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
             remind: Callable[[dict], str] | None = None, scope: str = "", quota: str = "",
             slipped: frozenset[str] = frozenset()) -> str:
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
        content = "".join(_work_row(row, m, base, remind, row["ticket"]["key"] in slipped) for row in items)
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
