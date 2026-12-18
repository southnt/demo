"""Read-only project and scope projections for the review page."""
from html import escape as esc

from nippo.review import handoffs, slips, workload
from nippo.review.cards import key_link
from nippo.review.config import ProjectCfg
from nippo.review.rules import Masker
from nippo.sources import to_ict


def slip_panel(snap: dict, base: str | None) -> tuple[str, frozenset[str]]:
    if not snap.get("activity_coverage"):
        return "", frozenset()
    rows, complete = slips.history(snap)
    flagged = frozenset(r.key for r in rows if r.flagged)
    qualifier = "" if complete else "ít nhất "
    entries = []
    for row in rows:
        key = esc(row.key)
        edits = "".join(
            f'<li><a href="#ev-due-{e["id"]}" title="Bằng chứng trong nhật ký"><time>{to_ict(e["time"]):%d/%m %H:%M}</time></a> · '
            f'{esc(e["old"] or "—")} → {esc(e["new"] or "—")}</li>' for e in row.edits
        )
        entries.append(
            f'<details><summary><b>{key}</b> · {qualifier}{row.postponements} lần dời '
            f'· {row.net_days:+d} ngày</summary><ul id="ev-slip-{key}">{edits}</ul>'
            f'{key_link(row.key, base)}</details>'
        )
    n = len(flagged)
    shown = min(n, 3)
    body = "".join(entries[:shown]) if n else "<p>Chưa thấy ticket đạt ngưỡng.</p>"
    if len(entries) > shown:
        body += (f'<details><summary>Xem thêm {len(entries) - shown} ticket đổi hạn</summary>'
                 f'{"".join(entries[shown:])}</details>')
    warning = "" if complete else '<p class="warn">Chỉ tính các thay đổi đã đọc được.</p>'
    count = str(n) if complete else f"đã thấy {n}"
    panel = (f'<section class="tablecard planning slips"><h2>Hạn bị dời nhiều lần ({count})</h2>'
             '<p class="sub">Toàn dự án · 7 ngày · Dời từ 2 lần hoặc tăng ròng từ 7 ngày. '
             'Không tính ngày khi đặt hoặc bỏ hạn.</p>'
             f'{warning}{body}</section>')
    return panel, flagged


def _owner(pid: int | None, m: Masker) -> str:
    if pid is None:
        return "Chưa giao"
    name = m.label(pid)
    if len(m.exact.get(name.lower(), ())) > 1:
        return f"{esc(name)} ({m.code[pid]})"
    return esc(name)


def _handoffs(snap: dict, filters: dict, cfg: ProjectCfg, m: Masker, base: str | None) -> str:
    labels = cfg.handoff_statuses
    groups = handoffs.queue(snap, filters["active_statuses"], labels)
    end = to_ict(snap["fetched_at"])
    sections = []
    for status, group in groups.items():
        heading = f'{esc(status)} ({len(group)})'
        if labels:
            heading += " · " + esc(labels[status])
        items = []
        for entry in group:
            issue = entry.issue
            wait = "Thời gian chờ chưa xác định"
            if entry.entered:
                days = (end - entry.entered).days
                duration = f"{days} ngày" if days else "dưới 1 ngày"
                wait = f"Chờ {duration} · từ {entry.entered:%d/%m %H:%M} ICT"
            items.append(f'<li>{key_link(issue["key"], base)} {esc(issue["title"])}'
                         f'<div class="sub">{_owner(issue["assignee_id"], m)} · '
                         f'Hạn {esc(issue["due"] or "—")} · {wait}</div></li>')
        sections.append(f'<h3>{heading}</h3><ul>{"".join(items)}</ul>')
    head = (f'<summary>Chờ bàn giao / nghiệm thu ({sum(map(len, groups.values()))})</summary>'
            '<p class="sub">Toàn dự án · Ngoài các trạng thái đang xét · Chỉ xem</p>')
    return head + ("".join(sections) or "<p>Chưa có ticket chờ bàn giao hoặc nghiệm thu.</p>")


def _cell(label: str, keys: list[str], base: str | None, value: str = "") -> str:
    content = f'<span>{label}</span><b>{value or len(keys)}</b>'
    if not keys:
        return f'<div>{content}</div>'
    links = " ".join(key_link(key, base) for key in keys)
    return f'<details><summary>{content}</summary>{links}</details>'


def _workload(snap: dict, filters: dict, cfg: ProjectCfg, m: Masker, base: str | None) -> str:
    people = workload.by_person(snap["issues"], cfg, filters, to_ict(snap["fetched_at"]).date())
    columns = {"overdue": "Trễ hạn", "today": "Hôm nay", "tomorrow": "Ngày mai", "upcoming": "2–7 ngày"}
    rows = []
    for pid in sorted(people, key=lambda p: (p is None, _owner(p, m).casefold())):
        person = people[pid]
        cells = "".join(_cell(label, person.deadlines.get(k, []), base) for k, label in columns.items())
        cells += _cell("Đã khai báo", person.estimated, base, f"{person.hours.normalize():f}h")
        cells += _cell("Thiếu estimate", person.missing, base)
        rows.append(f'<h3>{_owner(pid, m)}</h3><div class="pressure">{cells}</div>')
    head = (f'<summary>Áp lực hạn theo người ({len(rows)})</summary>'
            '<p class="sub">Theo bộ lọc · Tổng estimate đã khai báo trên mọi ticket trong phạm vi, '
            'kể cả ticket chưa có hạn. Bấm vào số để xem mã ticket.</p>')
    return head + ("".join(rows) or "<p>Không có ticket trong phạm vi hiện tại.</p>")


def lanes(snap: dict, state: dict, cfg: ProjectCfg, m: Masker, base: str | None) -> str:
    if not snap or not state.get("filters"):
        return ""
    note = "" if state.get("coverage", {}).get("complete") else '<p class="warn">Chỉ tính ticket đã đọc.</p>'
    return "".join(f'<details class="tablecard planning">{view(snap, state["filters"], cfg, m, base)}'
                   f'{note}</details>' for view in (_handoffs, _workload))
