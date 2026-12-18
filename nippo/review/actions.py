"""Deterministic recommendations for scoped snapshot tickets, independent of reminder eligibility."""

from datetime import date

ASSIGN = "Giao người xử lý"


def days_until(due: str, today: date) -> int | None:
    """Older snapshots may predate ingestion validation."""
    try:
        return (date.fromisoformat(due) - today).days if due else None
    except (TypeError, ValueError):
        return None


def _recommend(it: dict, today: date) -> tuple[int, str, str] | None:
    """Pick the first applicable priority, retaining deadline urgency even without an owner."""
    unassigned = it["assignee_id"] is None
    days = days_until(it["due"], today)
    if days is not None:
        if days < 0:
            return 1, ASSIGN if unassigned else "Xác nhận tiến độ và ngày hoàn thành mới", f"Trễ {-days} ngày"
        if days == 0:
            return 2, ASSIGN if unassigned else "Xác nhận sẵn sàng hoặc vướng mắc", "Hạn hôm nay"
        if days == 1:
            return 3, ASSIGN if unassigned else "Kiểm tra khả năng bàn giao", "Hạn ngày mai"
    if unassigned:
        return 4, ASSIGN, "Chưa có người xử lý"
    if it["status"] == "In Progress":
        fields = (("start", "ngày bắt đầu"), ("due", "hạn"), ("estimate", "estimate"))
        missing = [label for field, label in fields if it[field] in (None, "")]
        if missing:
            return 5, "Bổ sung thông tin còn thiếu", "Thiếu " + ", ".join(missing)
    if it["status"] == "Resolved":
        return 6, "Xác nhận nghiệm thu / đóng", "Đã xử lý"
    if days is not None and 2 <= days <= 7:
        return 7, "Theo dõi tiến độ", f"Hạn sau {days} ngày"  # so every radar ticket has a row to filter to
    return None


def rank(issues: list[dict], today: date) -> list[dict]:
    """Sort by urgency, dated tickets first, then numeric suffix with a stable key tie-break."""
    rows = []
    for it in issues:
        if choice := _recommend(it, today):
            priority, action, reason = choice
            rows.append({"key": it["key"], "title": it["title"], "assignee_id": it["assignee_id"],
                         "assignee": it["assignee"] or "—", "due": it["due"], "priority": priority,
                         "action": action, "reason": reason})
    return sorted(rows, key=lambda r: (r["priority"], r["due"] or "9999-12-31",
                                       int(r["key"].rsplit("-", 1)[-1]), r["key"]))
