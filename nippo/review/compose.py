"""Reminder comments from reviewed templates: Japanese or Vietnamese, three tones. No model writes these.

The comment goes on the ticket itself, so it names no ticket, blames nobody and mentions nobody but the assignee by
name; Backlog notifies the assignee through notifiedUserId (added at send, from the assignee id, never from text).
"""

from __future__ import annotations

TONES = {"standard": "chuẩn", "gentle": "nhẹ nhàng", "short": "ngắn"}
# The per-draft buttons: code turns each into a tone Intent itself (no model, no name masking).
# key → (button text, tone, lang)
QUICK: dict[str, tuple[str, str | None, str | None]] = {
    "gentle": ("Viết nhẹ nhàng hơn", "gentle", None), "short": ("Viết ngắn gọn hơn", "short", None),
    "standard": ("Viết giọng chuẩn", "standard", None), "vi": ("Viết bằng tiếng Việt", None, "vi"),
    "ja": ("Viết bằng tiếng Nhật", None, "ja")}
FIELD = {"ja": {"no_start": "開始日", "no_due": "期限日", "no_estimate": "予定時間"},
         "vi": {"no_start": "ngày bắt đầu", "no_due": "hạn hoàn thành", "no_estimate": "estimate (số giờ dự kiến)"}}

_OPEN = {
    ("ja", "standard"): "{name}さん\nお疲れ様です。本チケットについて、以下の点をご確認ください。",
    ("ja", "gentle"): "{name}さん\nお疲れ様です。お忙しいところ恐れ入ります。\n本チケットについて、お手すきの際に以下をご確認いただけますと幸いです。",
    ("ja", "short"): "{name}さん",
    ("vi", "standard"): "Chào {name},\nTicket này cần bạn kiểm tra các điểm sau:",
    ("vi", "gentle"): "Chào {name},\nMình biết bạn đang bận, khi nào tiện bạn xem giúp ticket này nhé:",
    ("vi", "short"): "{name} ơi,",
}
_CLOSE = {
    ("ja", "standard"): "お手数ですが、入力・更新をお願いいたします。",
    ("ja", "gentle"): "ご不明な点があればお気軽にお知らせください。どうぞよろしくお願いいたします。",
    ("ja", "short"): "よろしくお願いします。",
    ("vi", "standard"): "Bạn cập nhật giúp mình nhé. Cảm ơn bạn.",
    ("vi", "gentle"): "Có gì vướng thì cứ nhắn mình. Cảm ơn bạn nhiều!",
    ("vi", "short"): "Cảm ơn!",
}


def _lines(row: dict, lang: str, tone: str) -> list[str]:
    out = []
    if "overdue" in row["flags"]:
        due, status = row["due"], row["status"]
        if lang == "ja":
            out.append(f"期限日（{due}）を過ぎていますが、ステータスが「{status}」のままです。完了見込み日の更新をお願いします。"
                       if tone != "short" else f"期限日（{due}）超過：見込み日の更新")
        else:
            out.append(f"Hạn hoàn thành ({due}) đã qua nhưng ticket vẫn ở trạng thái {status}. Nhờ bạn cập nhật ngày dự kiến xong."
                       if tone != "short" else f"quá hạn {due}: cập nhật ngày dự kiến xong")
    missing = [FIELD[lang][c] for c in ("no_start", "no_due", "no_estimate") if c in row["flags"]]
    if missing:
        if lang == "ja":
            out.append(f"{'・'.join(missing)}が未入力です。" if tone != "short" else f"{'・'.join(missing)}の入力")
        else:
            out.append(f"Ticket chưa có {', '.join(missing)}." if tone != "short" else f"điền {', '.join(missing)}")
    return out


def compose(row: dict, tone: str = "standard", lang: str = "ja") -> str:
    """One comment for all of a ticket's findings."""
    tone = tone if tone in TONES else "standard"
    lang = lang if lang in FIELD else "ja"
    name = row["assignee"] or ""
    lines = _lines(row, lang, tone)
    if tone == "short":
        body = ("、".join(lines) + "をお願いします。") if lang == "ja" else ("Cập nhật giúp: " + "; ".join(lines) + ".")
        return f"{_OPEN[lang, tone].format(name=name)}\n{body}\n{_CLOSE[lang, tone]}"
    bullet = "・" if lang == "ja" else "- "
    return "\n".join([_OPEN[lang, tone].format(name=name), *(bullet + ln for ln in lines), _CLOSE[lang, tone]])
