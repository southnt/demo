"""Advisory Chat panel. The current snapshot supplies titles, never the Chat store."""
from datetime import datetime, timedelta
from html import escape as esc

from nippo.links import issue_url
from nippo.review import chat_signal_store
from nippo.review.chat_signals import ChatSignal, tickets
from nippo.sources import ICT

REASONS = {"budget": "hết lượt gọi", "rate": "chạm giới hạn lượt gọi mỗi phút",
           "timeout": "quá thời gian", "down": "không đọc được Google Chat",
           "disconnected": "chưa kết nối Google Chat", "more_pages": "còn trang tin chưa đọc",
           "more_spaces": "còn space chưa quét", "root_missing": "thiếu tin gốc", "malformed": "dữ liệu không hợp lệ"}
REL = {"assignee_verified": "trùng tên người phụ trách", "other": "tên trên Chat chưa khớp người phụ trách (có thể cùng một người)",
       "unknown": "chưa rõ quan hệ với người phụ trách"}


def _time(value):
    return datetime.fromisoformat(value).astimezone(ICT).strftime("%d/%m/%Y %H:%M ICT")


def _row(s: ChatSignal, title: str, base: str | None, first: bool) -> str:
    url = issue_url(s.key, base)
    subject = esc(f"{s.key} · {title}")
    ticket = "Chưa có địa chỉ Backlog"
    if url:
        anchor = f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">'
        subject = f"{anchor}{subject}</a>"
        ticket = anchor + "Mở ticket ↗</a>"
    mention = " · Có nhắc đến bạn" if s.mentions_me else ""
    target = f' id="chat-signal-{esc(s.key)}"' if first else ""
    return (f'<article{target}><h3><span class="status">💬 Cần xác minh</span> {subject}</h3>'
            f'<p>{_time(s.time)} · Chat có cụm “{esc(s.phrase)}”<br>'
            f'{esc(s.sender)} · {REL[s.sender_rel]}{mention}<br>'
            f'Backlog khi quét · {esc(s.backlog_status)} · cập nhật {esc(s.backlog_updated or "chưa rõ")}</p>'
            '<p>Xác nhận bản sửa đã sẵn sàng để test lại chưa và ai sẽ kiểm tra.</p>'
            f'<a href="{esc(s.link)}" target="_blank" rel="noopener noreferrer">Mở tin Chat ↗</a> · {ticket}</article>')


def panel(root, cfg, snap, base, form):
    if not snap:
        return "", frozenset()
    head = ('<section id="chat-signals" class="tablecard planning"><h2>Tín hiệu bàn giao từ Chat</h2>'
            '<p class="sub">Chat chỉ cho biết có người đã nói; chưa chứng minh việc đã làm hay đã bàn giao.</p>')
    if not cfg.chat_signals.enabled:
        return (head + '<p class="sub">Quét Chat đang tắt. Kiểm tra chat_signals.enabled và '
                'chat_signals.spaces trong review.json.</p></section>', frozenset())
    if form:
        head += f'<form method="post" action="/review/act">{form}<button class="go">💬 Quét Chat</button></form>'
    hours = cfg.chat_signals.lookback_hours
    head += f'<p class="sub">Toàn dự án · {hours} giờ qua · Chỉ lưu lần quét mới nhất</p>'
    if cfg.chat_signals.spaces == "all":
        head += '<p class="sub">Phạm vi: quét các space có nhắc mã dự án trong 30 ngày qua.</p>'
    try:
        result = chat_signal_store.load(root, cfg)
        if result is None:
            return head + "<p>Chưa quét với cấu hình này.</p></section>", frozenset()
        head += f'<p class="sub">Quét lúc {_time(result.scanned_at)}</p>'
        if cfg.chat_signals.spaces == "all":
            head += f'<p class="sub">Đã quét {result.scanned_count} space.</p>'
            if not result.discovered_spaces and result.coverage == "complete":
                return head + "<p>Trong lần quét này, chưa thấy space nào nhắc mã dự án trong 30 ngày.</p></section>", frozenset()
        if result.coverage == "partial":
            why = ", ".join(REASONS[r] for r in result.reasons)
            head += f'<p class="warn">Chưa quét đủ: {esc(why)}</p>'
        issues = tickets(cfg, snap)
        now = datetime.now(ICT)
        fresh = [s for s in result.signals if s.key in issues
                 and now - timedelta(hours=hours) <= datetime.fromisoformat(s.time) <= now]
        keys, rows = set(), []
        for s in fresh:
            rows.append(_row(s, issues[s.key]["title"], base, s.key not in keys))
            keys.add(s.key)
        if not rows and result.coverage == "complete":
            rows.append("<p>Không có tín hiệu còn hạn cho các ticket hiện tại trong lần quét này.</p>")
        return head + "".join(rows) + "</section>", frozenset(keys)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return head + '<p class="warn">Không xác minh được dữ liệu Chat. Hãy quét lại.</p></section>', frozenset()
