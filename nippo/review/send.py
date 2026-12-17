"""Send one approved reminder comment: a separate press, outside the graph, never by the model.

Order of checks (any failure sends nothing):
1. The approval record is intact (hash) and was not sent before.
2. Config allows a real send to this issue (project declared, send_only allowlist); NIPPO_SEND gave us the tools.
3. Re-read the issue (read tool): owner, status and the reminded fields must be what the human approved.
4. The assignee is still a project member; the write tool takes exactly these arguments (else nobody is notified).
5. Ledger reserve: cooldown / per-person / per-project limits re-checked in the same transaction that writes the row.
Then add_issue_comment, notifying the assignee id only. A timeout or an answer without a comment id → "unknown".
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

from nippo.delivery import LOOKUP_TIMEOUT, SEND_TIMEOUT, NotSent, Unknown, _fits, _receipt, body_problem
from nippo.review import config
from nippo.review.graph import digest
from nippo.review.ledger import Ledger, LimitHit
from nippo.review.rules import facts, norm_issue
from nippo.sources import call

Tools = tuple[dict[str, Any], dict[str, Any]]
OpenTools = Callable[[], Awaitable[Tools]]
FIELD_VI = {"status": "trạng thái", "assignee_id": "người phụ trách", "start": "ngày bắt đầu", "due": "hạn",
            "estimate": "estimate"}

__all__ = ["NotSent", "Unknown", "check", "send"]


def check(rec: dict, cfg: config.ProjectCfg, ledger: Ledger, can_send: bool) -> str:
    """Why this approval cannot be sent now ("" = the button may be shown). Re-checked at send."""
    if rec.get("sha") != digest(rec):
        return "bản duyệt đã bị sửa sau khi duyệt"
    if ledger.get(rec["approval_id"]):
        return "đã gửi hoặc đang gửi"
    if why := body_problem(rec["body"]):
        return why
    if not isinstance(rec.get("assignee_id"), int):
        return "ticket chưa giao người phụ trách"
    if why := cfg.send_lock(rec["key"]):
        return why
    if not can_send:
        return "gửi đang tắt (cần NIPPO_SEND=1 và MHUB_API_KEY trong .env)"
    return ""


def _changed(approved: dict, now: dict) -> list[str]:
    return [FIELD_VI[k] for k in approved if approved.get(k) != now.get(k)]


async def _send(rec: dict, cfg: config.ProjectCfg, ledger: Ledger, open_tools: OpenTools, say: Callable[[str], None]) -> str:
    try:
        _, bl = await open_tools()
        say(f'Đang đọc lại {rec["key"]} (chỉ đọc)…')
        it = await asyncio.wait_for(call(bl["get_issue"], {"issueKey": rec["key"]}), LOOKUP_TIMEOUT)
        diff = _changed(rec["facts"], facts(norm_issue(it)))
        if diff:
            raise NotSent(f'{rec["key"]} đã đổi {", ".join(diff)} từ lúc duyệt: không gửi. Chạy review lại để xem tình hình mới.')
        users = await asyncio.wait_for(call(bl["get_project_users"], {"projectKey": rec["project"]}), LOOKUP_TIMEOUT)
        if not any(isinstance(u, dict) and u.get("id") == rec["assignee_id"] for u in users or []):
            raise NotSent(f'Người phụ trách (Backlog id {rec["assignee_id"]}) không còn trong dự án: không gửi.')
        tool = bl["add_issue_comment"]
        args = {"issueKey": rec["key"], "content": rec["body"], "notifiedUserId": [rec["assignee_id"]]}
        if not _fits(tool, args):
            raise NotSent("Tool add_issue_comment của M-HUB không nhận đúng tham số: không gửi.", failed=True)
    except NotSent:
        raise
    except Exception as exc:  # noqa: BLE001 - network / M-HUB before any write: nothing went out
        raise NotSent(f"Chưa gửi: không đọc lại được issue qua M-HUB ({type(exc).__name__}). Thử lại sau.", failed=True) from exc
    try:
        ledger.reserve(rec, cfg.limits)
    except LimitHit as exc:
        raise NotSent(str(exc)) from exc
    say(f'Đang comment vào {rec["key"]}…')
    try:
        res = await asyncio.wait_for(call(tool, args), SEND_TIMEOUT)
    except (Exception, asyncio.CancelledError) as exc:  # it may still be out: never retried automatically
        ledger.finish(rec["approval_id"], "unknown", error=type(exc).__name__)
        raise Unknown(f'Không rõ đã comment vào {rec["key"]} chưa ({type(exc).__name__}). Mở Backlog kiểm tra trước.') from exc
    receipt = _receipt("backlog", res, rec["key"])
    if not receipt:
        ledger.finish(rec["approval_id"], "unknown", error="không có mã comment trong kết quả")
        raise Unknown("M-HUB trả lời nhưng không có mã comment: không rõ đã gửi chưa. Mở Backlog kiểm tra.")
    ledger.finish(rec["approval_id"], "sent", receipt=json.dumps(receipt))
    return f'Đã comment vào {rec["key"]} và báo cho {rec["assignee"]}.'


def send(rec: dict, cfg: config.ProjectCfg, ledger: Ledger, open_tools: OpenTools | None,
         say: Callable[[str], None] = lambda _: None) -> str:
    if why := check(rec, cfg, ledger, open_tools is not None):
        raise NotSent(f"Không gửi: {why}.")
    assert open_tools is not None
    return asyncio.run(_send(rec, cfg, ledger, open_tools, say))
