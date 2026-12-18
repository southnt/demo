"""Native disclosures for the four read-only review projections."""
from html import escape as esc
from itertools import groupby

from nippo.review import agenda, delta, handoffs, milestones, outcomes
from nippo.review.cards import key_link
from nippo.review.graph import thread
from nippo.review.planning_view import _cell


def _delta(comp, groups, previous, filters, base, complete):
    if not comp:
        return "<p>Chưa có lượt trước để so sánh</p>"
    body = '<p class="sub">So vấn đề theo cùng bộ lọc hiện tại. Các thay đổi trường xét toàn dự án.</p>'
    if not previous:
        body += '<p class="warn">Chưa đọc được phạm vi lượt trước.</p>'
    elif any(set(previous[k]) != set(filters[k]) for k in delta.FILTERS):
        body += '<p class="warn">Phạm vi hai lượt khác nhau. Xem riêng các ticket đổi phạm vi.</p>'
    for name, items in groups.items():
        if name == delta.GONE and not complete:
            body += f'<p>{name} · Chưa xác định</p>'
            continue
        links = "".join(f'<li>{key_link(key, base)} {esc(note)}</li>' for key, note in items.items())
        body += (f'<details><summary>{name} ({len(items)})</summary><ul>{links}</ul></details>'
                 if links else f'<p class="sub">{name} (0)</p>')
    return body


def _event(eid, label):
    return f'<a href="#ev-event-{eid}">{label}</a>'


def _reminders(rows, base):
    if not rows:
        return "<p>Chưa có lượt nhắc đã gửi trong 7 ngày tính đến lúc đọc.</p>"
    body = '<p class="sub">7 ngày · So các trường lúc duyệt với lúc đọc, đối chiếu nhật ký sau giờ nhắc. Hoạt động có thể gồm bình luận nhắc nếu thiếu mã.</p>'
    for kind in (outcomes.CHANGED, outcomes.UNCHANGED, delta.GONE, outcomes.UNKNOWN):
        group = [r for r in rows if r["kind"] == kind]
        body += f'<h3>{kind} ({len(group)})</h3>'
        items = []
        for r in group:
            link = _event(r["event"]["id"], "Nhật ký") if r["event"] else ""
            items.append(f'<li>{key_link(r["key"], base)} · {r["sent"]:%d/%m %H:%M} ICT '
                         f'<div class="sub">{esc(r["note"])} {link}</div></li>')
        if items:
            body += f'<ul>{"".join(items)}</ul>'
    return body


def _milestones(snap, waiting, base):
    body = '<p class="sub">Toàn dự án · Chỉ tính milestone đầu tiên của mỗi ticket.</p>'
    for name, (release, cells) in milestones.readiness(snap, waiting).items():
        note = (release or "Chưa đọc được ngày milestone") if name else ""
        body += f'<h3>{esc(name or "Không có milestone")} <small>{esc(note)}</small></h3>'
        body += '<div class="pressure health">'
        for label, keys in cells.items():
            if label == "Sau milestone" and not release:
                body += f'<div><span>{label}</span><b>—</b></div>'
            else:
                body += _cell(label, keys, base)
        body += '</div>'
    return body if snap["issues"] else "<p>Chưa có ticket trong danh sách.</p>"


def _agenda(rows, more, title, base):
    if not rows:
        return "<p>Chưa có nội dung cần thảo luận.</p>"
    text = [title]
    body = f'<p class="sub">{esc(title)}</p>'
    for topic, group in groupby(rows, lambda r: r["topic"]):
        body += f'<h3>{topic}</h3><ul>'
        text.append("\n" + topic)
        for r in group:
            it = r["issue"]
            owner = (it["assignee"] or "Chưa rõ") if it["assignee_id"] is not None else "Chưa giao"
            line = f'{owner} · {r["question"]}'
            text.append(f'{r["key"]} · {line} ({r["reason"]})')
            links = " ".join(_event(eid, f"{at:%d/%m %H:%M}") for at, eid in r["events"][:3])
            body += (f'<li>{key_link(r["key"], base)} · {esc(line)}'
                     f'<div class="sub">{esc(r["reason"])} {links}</div></li>')
        body += '</ul>'
    if more:
        text.append(f"và {more} ticket khác")
        body += f'<p>{text[-1]}</p>'
    plain = esc("\n".join(text))
    return body + f'<details class="copy"><summary>Văn bản để sao chép</summary><pre>{plain}</pre></details>'


def _previous_filters(site, comp, hist):
    # Use the baseline branch as it stood when compare first ran, even if the
    # older review is edited later. Both threads use time-ordered checkpoint IDs.
    if comp:
        first = next((cp for cp in reversed(hist) if cp.values.get("comparison") == comp), None)
        if first:
            cp = next(site.app.checkpointer.list(thread(comp["run_id"]), before=first.config, limit=1), None)
            if cp:
                return cp.checkpoint["channel_values"].get("filters")
    return None


def panels(site, snap, state, cfg, base, hist):
    if not snap or not state.get("filters") or "actions" not in state:
        return ""
    filters = state["filters"]
    complete = state["coverage"]["complete"]
    warn = "" if complete else '<p class="warn">Danh sách chưa đủ. Chỉ tính ticket đã đọc.</p>'
    comp = state.get("comparison")
    previous = _previous_filters(site, comp, hist)
    groups = delta.groups(state, snap, previous) if comp else {}
    stamp = delta.stamp(comp) if comp else ""
    reminders = outcomes.history(site, snap, complete)
    queue = handoffs.queue(snap, filters["active_statuses"], cfg.handoff_statuses)
    waiting = {h.issue["key"] for group in queue.values() for h in group}
    rows, more = agenda.build(snap, state, cfg, waiting, groups, reminders)
    title = f'{snap["project"]} · Họp nhanh · {state["today"]}' + (f" · {stamp}" if stamp else "")
    sections = [
        ("delta", "So với lượt trước", stamp, _delta(comp, groups, previous, filters, base, complete)),
        ("outcomes", "Kết quả sau khi nhắc", f"{len(reminders)} lượt", _reminders(reminders, base)),
        ("milestones", "Sức khỏe milestone", "", _milestones(snap, waiting, base)),
        ("agenda", "Chuẩn bị họp nhanh", f"{len(rows)} ticket", _agenda(rows, more, title, base)),
    ]
    return "".join(f'<details class="tablecard planning insights" id="{key}"><summary>{label} '
                   f'<small>{detail}</small></summary>{warn}{body}</details>' for key, label, detail, body in sections)
