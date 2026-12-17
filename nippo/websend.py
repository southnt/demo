"""Page parts for delivery: the review card's channel choice, the contact picker, and the Send card.

All text is escaped. Every form re-checks on the server (webrun.py / delivery.py): these only show what is allowed.
"""

from __future__ import annotations

import html
from datetime import date
from typing import Any

from nippo import contacts
from nippo.delivery import CHANNELS, approvals, body_problem, live, missing
from nippo.report import suggest
from nippo.sources import ISSUE_KEY

esc = html.escape
CONFIRM_SEND = "Gửi bằng tài khoản M-HUB của bạn? Tin đã gửi không thu hồi được."


def _hidden(**kv: str) -> str:
    return "".join(f'<input type="hidden" name="{k}" value="{esc(str(v))}">' for k, v in kv.items())


def _where(channel: str, task_id: str, contact: dict) -> str:
    """Destination in words: what the human confirms."""
    name = esc(contact.get("name", ""))
    if channel == "backlog":
        bid = contact.get("backlog_id")
        return f"Comment vào {esc(task_id)}, báo cho {name}" + (f" (Backlog id {esc(str(bid))})" if bid else "")
    return f'Tin nhắn riêng cho {name} &lt;{esc(contact.get("email", ""))}&gt;'


def review_parts(a: dict, form: str) -> tuple[str, str]:
    """(rows for the review card's <dl>, the channel-change form) from the interrupt payload."""
    channel = a.get("channel", "")
    if channel not in CHANNELS:  # a draft paused by older code: no channel parts
        return "", ""
    why = (a.get("channels") or {}).get(channel, "")
    label, readers = CHANNELS[channel]
    rows = (f"<dt>Kênh (soạn cho)</dt><dd>{esc(label)} · <small>{esc(readers)}</small>"
            + (f'<br><small class="warn">Chưa gửi được qua kênh này: {esc(why)}. Vẫn duyệt và lưu file được.</small>' if why else "")
            + "</dd>")
    if a.get("send_problem"):
        rows += f'<dt>Lưu ý</dt><dd class="warn">Nội dung này sẽ không gửi được: {esc(a["send_problem"])}. Sửa nội dung trước khi duyệt.</dd>'
    radios = "".join(
        f'<label><input type="radio" name="channel" value="{k}" required> {esc(v[0])}'
        f'{f" <small>({esc(r)})</small>" if (r := (a.get("channels") or {}).get(k)) else ""}</label><br>'
        for k, v in CHANNELS.items() if k != channel)
    change = (f'<details><summary>Đổi kênh (agent soạn lại cho kênh mới, gọi model)</summary>'
              f'<form method="post" action="/decide">{form}{_hidden(action="channel")}{radios}'
              f"<button>Đổi kênh và soạn lại</button></form></details>")
    return rows, change


def _picker(site: Any, day: date, row: dict, i: int) -> str:
    t, pre = row["task"], contacts.suggest(site.root, day, row)
    members = contacts.members(site.root, day, t["id"])
    senders = contacts.senders(site.root, day)
    opts = "".join(f'<option value="{esc(e)}">{esc(n)}</option>' for n, e in senders)
    mem = "".join(f'<option value="{m["id"]}"{" selected" if m["id"] == pre.get("backlog_id") else ""}>{esc(m["name"])}</option>'
                  for m in members)
    pick = (f'<label>Tài khoản Backlog (để báo khi comment) <select name="backlog_id"><option value="">— không chọn —</option>{mem}</select></label>'
            if members else '<p class="sub">Chưa có danh sách thành viên Backlog (dữ liệu lấy trước bản này): bấm Chạy lại ngày để lấy.</p>'
            if ISSUE_KEY.fullmatch(t["id"]) else "")
    ch = t.get("channel")
    chans = "".join(f'<label><input type="radio" name="channel" value="{k}"{" checked" if k == ch else ""}> {esc(v[0])}</label> '
                    for k, v in CHANNELS.items())
    lang = pre.get("lang", "vi")
    form = _hidden(token=site.token, date=day.isoformat(), action="contact", task_id=t["id"])
    blocked = suggest(row)["kind"] == "follow_up"
    need = ("" if blocked else " required")
    hint = ("Để trống: hỏi khi nào xong (việc đang bị chặn)." if blocked else "Ví dụ: gửi lại report, báo đã sửa xong, hỏi lại yêu cầu.")
    prefill = "" if blocked else esc(row.get("next_action_vi", ""))
    return f"""<details class="pick"><summary>✉ {esc(t["id"])}: {esc(row.get("blocker") or t.get("title", ""))}</summary>
<form method="post" action="/decide" class="pick">{form}
<label>Tên người nhận <input name="name" value="{esc(pre.get("name", ""))}" required maxlength="80"></label>
<label>Email (để nhắn riêng trên Chat) <input name="email" type="email" list="senders-{i}" value="{esc(pre.get("email", ""))}"></label>
<datalist id="senders-{i}">{opts}</datalist>{pick}
<label>Muốn nói gì (agent soạn theo ý này) <textarea name="purpose" rows="2" maxlength="300"{need}>{prefill}</textarea></label>
<small>{hint}</small>
<label>Ngôn ngữ <select name="lang"><option value="vi"{" selected" if lang == "vi" else ""}>Tiếng Việt</option><option value="ja"{" selected" if lang == "ja" else ""}>日本語</option></select></label>
<fieldset><legend>Kênh (agent soạn cho kênh này)</legend>{chans}<small>Không chọn: comment Backlog nếu là issue, ngược lại nhắn riêng.</small></fieldset>
<label><input type="checkbox" name="save" value="1" checked> Lưu người nhận vào plans/{day}.json cho lần sau</label>
<button>Soạn tin (gọi model)</button>
<small>Gợi ý lấy từ người viết căn cứ mới nhất: hãy kiểm tra đúng là người cần nhắc.</small></form></details>"""


def pickers(site: Any, day: date, st: Any, blocked: bool) -> str:
    """Report rows the human can draft a message for, once the run has ended and nothing waits.
    Blocked rows first (a follow-up); any other row too, with what to say written by the human."""
    if blocked or st.next or st.interrupts:
        return ""
    done = {r["task_id"] for r in approvals(site.root, day) if r["send"]}  # unsent ones may be redone
    rows = [r for r in st.values.get("rows", []) if "overdue" in r and r["task"]["id"] not in done]
    if not rows:
        return ""
    stuck = [r for r in rows if suggest(r)["kind"] == "follow_up"]
    other = [r for r in rows if r not in stuck]
    html = ""
    if stuck:
        html += ('<section class="picks"><h2>Việc bị chặn: chọn người nhận để soạn tin nhắc</h2>'
                 '<p class="sub">Người nhận do bạn chọn, không do model chọn. Soạn xong sẽ hiện thẻ duyệt như thường.</p>'
                 + "".join(_picker(site, day, r, i) for i, r in enumerate(stuck)) + "</section>")
    if other:
        html += ('<section class="picks"><h2>✉ Soạn tin cho một việc khác</h2>'
                 '<p class="sub">Chọn việc, người nhận và ghi muốn nói gì; agent soạn, bạn duyệt rồi mới gửi.</p>'
                 + "".join(_picker(site, day, r, len(stuck) + i) for i, r in enumerate(other)) + "</section>")
    return html


def _state(site: Any, day: date, rec: dict) -> str:
    led, form = rec["send"], _hidden(token=site.token, date=day.isoformat(), task_id=rec["task_id"])
    if rec["bad"]:
        return '<p class="warn">File duyệt đã bị sửa sau khi duyệt: không gửi được. Hãy duyệt lại.</p>'
    if led.get("state") == "sent":
        r = led.get("receipt") or {}
        url = r.get("url") if isinstance(r, dict) and str(r.get("url", "")).startswith("https://") else ""
        link = f' · <a href="{esc(url)}" target="_blank" rel="noopener noreferrer">mở</a>' if url else ""
        how = " (bạn xác nhận)" if led.get("manual") else ""
        return f'<p class="flash">✅ Đã gửi lúc {esc(str(led.get("at", "")))}{how}{link}</p>'
    if live(led):
        return '<p class="flash warn">⏳ Đang gửi (có thể ở một cửa sổ nippo web khác). Tải lại trang sau ít phút.</p>'
    if led.get("state") in ("sending", "unknown"):
        box = '<label><input type="checkbox" name="confirm" value="1" required> Tôi đã mở Chat/Backlog kiểm tra</label>'
        return (f'<p class="flash err" role="alert">⚠ Không rõ đã gửi chưa ({esc(str(led.get("error", "bị ngắt giữa chừng")))}). '
                f"Mở {esc(CHANNELS[rec['channel']][0])} để kiểm tra, rồi chọn một:</p>"
                f'<form method="post" action="/decide">{form}{_hidden(action="reconcile", verdict="sent")}{box}'
                f"<button>Đã thấy tin: đánh dấu đã gửi</button></form>"
                f'<form method="post" action="/decide">{form}{_hidden(action="reconcile", verdict="retry")}{box}'
                f"<button>Không thấy tin: cho phép gửi lại</button></form>")
    task = {"id": rec["task_id"], "contact": rec["contact"]}
    if why := missing(rec["channel"], task) or body_problem(rec["body"]):
        return f'<p class="warn">Không gửi được: {esc(why)}.</p>'
    if site.sender is None:
        return ('<p class="sub">Nút gửi đang tắt. Muốn bật: thêm <code>NIPPO_SEND=1</code> vào .env (cần MHUB_API_KEY) '
                "rồi khởi động lại <code>nippo web</code>.</p>")
    return (f'<form method="post" action="/decide">{form}{_hidden(action="send", approval_id=rec["approval_id"])}'
            '<label><input type="checkbox" name="confirm" value="1" required> Tôi đã đọc nội dung và nơi nhận; '
            "gửi bằng tài khoản M-HUB của tôi (tên tôi là người gửi)</label><br>"
            f'<button class="send" data-confirm="{esc(CONFIRM_SEND)}">📤 Gửi: {esc(CHANNELS[rec["channel"]][0])}</button></form>')


def send_cards(site: Any, day: date) -> str:
    """One card per approved draft of the day, read from outbox/ (survives a rerun of the day)."""
    cards = []
    for rec in approvals(site.root, day):
        if rec["bad"] or rec.get("channel") not in CHANNELS:
            cards.append(f'<section class="ask send"><h2>📤 {esc(str(rec.get("task_id", "")))}</h2>'
                         '<p class="warn">File duyệt đã bị sửa sau khi duyệt: không gửi được. Hãy duyệt lại.</p></section>')
            continue
        label, readers = CHANNELS[rec["channel"]]
        sent = rec["send"].get("state") == "sent"
        body = f'<pre class="body">{esc(str(rec["body"]))}</pre>'
        cards.append(
            f'<section class="ask send"><h2>📤 Bản đã duyệt: {esc(rec["task_id"])}</h2>'
            f'<dl><dt>Kênh</dt><dd>{esc(label)}</dd><dt>Ai đọc được</dt><dd>{esc(readers)}</dd>'
            f'<dt>Nơi nhận</dt><dd>{_where(rec["channel"], rec["task_id"], rec["contact"])}</dd>'
            f'<dt>Duyệt lúc</dt><dd>{esc(str(rec.get("approved_at", "")))}</dd></dl>'
            + (f"<details><summary>Nội dung</summary>{body}</details>" if sent else body)
            + _state(site, day, rec) + "</section>")
    return "".join(cards)
