"""Personal Chat reminders, with advisory grouping computed at display time."""
from datetime import datetime, timedelta
from html import escape as esc

from nippo.review import chat_mine_store
from nippo.review.chat_mine import Item
from nippo.sources import ICT

REASONS = {"budget": "hết lượt gọi", "rate": "chạm giới hạn lượt gọi mỗi phút",
           "timeout": "quá thời gian", "down": "không đọc được Google Chat",
           "disconnected": "chưa kết nối Google Chat", "more_pages": "còn trang tin chưa đọc",
           "malformed": "dữ liệu không hợp lệ"}
GROUPS = ("Quá hạn", "Hôm nay", "Được nhờ (chưa thấy bạn trả lời)", "Sắp tới", "Đã trả lời trong thread", "Khác")
LABELS = {"promise": "Bạn đã nói", "ask": "Có lời nhờ", "ping": "Gọi bạn", "fyi": "Nhắc đến bạn"}


def _time(value):
    return datetime.fromisoformat(value).astimezone(ICT).strftime("%d/%m/%Y %H:%M ICT")


def group(item: Item, now: datetime) -> int:
    if item.category == "fyi":
        return 5
    if item.replied:
        return 4
    if not item.due:
        return 2
    deadline = datetime.fromisoformat(item.due)
    if deadline < now:
        return 0
    return 1 if deadline.date() == now.date() else 3


def _row(i, form):
    title = LABELS[i.category] + (f" · {esc(i.sender)}" if i.sender else "")
    phrase = f"<p>“{esc(i.cue)}”</p>" if i.cue else ""
    when = _time(i.time)
    if i.due:
        when += f" · Hạn dự kiến {_time(i.due)}"
    if i.replied and i.category == "fyi":
        when += " · Đã trả lời trong thread"
    button = (f'<form method="post" action="/review/act">{form}'
              f'<input type="hidden" name="message_id" value="{esc(i.message_id)}">'
              '<button>Đã xem/xong</button></form>') if form else ""
    return (f'<li><strong>{title}</strong>{phrase}<p class="sub">{when}</p>'
            f'<a href="{esc(i.link)}" target="_blank" rel="noopener noreferrer">Mở tin Chat ↗</a>{button}</li>')


def panel(root, settings, scan_form, dismiss_form):
    if not settings.enabled:
        return ""
    scan = (f'<form method="post" action="/review/act">{scan_form}<button class="go">💬 Quét Chat</button></form>'
            if scan_form else "")
    count = 0
    try:
        result = chat_mine_store.load(root, settings)
        body = "<p>Chưa quét với cấu hình này.</p>"
        if result:
            now = datetime.now(ICT)
            groups = [[] for _ in GROUPS]
            for item in result.items:
                if now - timedelta(hours=settings.lookback_hours) <= datetime.fromisoformat(item.time) <= now:
                    groups[group(item, now)].append(item)
                    count += 1
            body = f'<p class="sub">Quét lúc {_time(result.scanned_at)}</p>'
            if result.reasons:
                why = ", ".join(REASONS[r] for r in result.reasons)
                body += f'<p class="warn">Chưa quét đủ: {esc(why)}</p>'
            elif not count:
                body += "<p>Không còn mục nào trong lần quét này.</p>"
            for title, items in zip(GROUPS, groups):
                if items:
                    rows = "".join(_row(i, dismiss_form) for i in sorted(items, key=lambda i: i.due))
                    rows = f"<ul>{rows}</ul>"
                    if title == "Khác":
                        body += f"<details><summary>Khác ({len(items)})</summary>{rows}</details>"
                    else:
                        body += f"<h3>{title}</h3>{rows}"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        body = '<p class="warn">Không xác minh được dữ liệu Chat. Hãy quét lại.</p>'
    return ('<section id="chat-mine" class="tablecard planning"><h2>Việc của tôi từ Chat '
            f'<span class="status">{count}</span></h2>{scan}'
            f'<p class="sub">Tất cả space có tên · {settings.lookback_hours} giờ qua · Không gồm tin nhắn riêng và nhóm.</p>'
            '<p class="sub">Chat chỉ cho biết bạn đã nói / có người nhờ; chưa chứng minh việc đã làm hoặc chưa làm.</p>'
            + body + '</section>')
