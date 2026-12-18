"""Project journal and validated daily summaries."""
from datetime import datetime
from html import escape as esc

from nippo.review import daily
from nippo.review.cards import key_link
from nippo.review.graph import masker
from nippo.sources import ICT


def _evidence(evidence: dict[str, list[dict]], base: str | None, prefix: str, *, week: bool) -> str:
    """Show individual edits, including resolutions superseded by a reopening."""
    rows = []
    linked = set()
    events = set()
    for key, changes in evidence.items():
        link = key_link(key, base) if key else "—"
        for index, item in enumerate(changes):
            anchor = f' id="{prefix}{esc(key)}"' if key and not index else ""
            at = datetime.fromisoformat(item["time"])
            if week and item["id"] not in events:
                event_anchor = f' id="ev-event-{item["id"]}"'
            else:
                event_anchor = ""
            events.add(item["id"])
            target = ""
            if week and item["category"] == "due_changed" and item["id"] not in linked:
                target = f' id="ev-due-{item["id"]}"'
                linked.add(item["id"])
            rows.append(f'<li{anchor}><time{target}>{at:%d/%m %H:%M:%S}</time> · {esc(item["actor"] or "—")} · '
                        f'{link} {esc(item["title"])} · <span{event_anchor}>{esc(item["text"])}</span></li>')
    return f'<details><summary>Xem bằng chứng</summary><ul>{"".join(rows)}</ul></details>'


def _daily_window(result: dict, bounds: tuple[datetime, datetime], coverage: dict, base: str | None,
                  panel: str, prefix: str, *, week: bool) -> str:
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
            '</details>' + _evidence(evidence, base, prefix, week=week) + '</div>')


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
                     f'<div>{_daily_window(result, bounds, coverage, base, panel, prefix, week=window == "7d")}</div>')
    opening = f'<form method="post" action="/review/act">{form}' if form else ""
    closing = "</form>" if form else ""
    return ('<section class="tablecard daily"><div class="daily-head"><h2>Nhật ký dự án · Toàn dự án</h2>'
            f'<p class="sub">Dữ liệu lúc {as_of:%H:%M} ICT · bấm ＋ Lượt mới để cập nhật</p></div>'
            f'{opening}<div class="daily-views" role="group" aria-label="Khoảng thời gian">'
            f'{"".join(views)}</div>{closing}</section>')
