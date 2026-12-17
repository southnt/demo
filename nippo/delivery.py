"""Deliver one approved follow-up: a Backlog comment that notifies the contact, or a private Google Chat message.

Safety rules (see task_plan.md, "send feature"):
- Only a human sends: approve in the graph writes an approval record; a second, separate button calls `send`.
  The model never gets a send tool; this module calls the M-HUB MCP tools itself.
- The destination comes from the plan contact the human set (Backlog numeric id, chat email), never from model text.
- The record is bound by a hash: a changed body, contact or channel is refused, so a stale form sends nothing.
- At most one send per day and task, across channels: an exclusive ledger file is created before the call.
  A timeout or an unreadable answer leaves the ledger "unknown": nothing retries until a human checks the channel.
- The body may not carry its own mentions or markup (Chat `<chat-user…>`, `users/all`; Backlog `<@U1>`, `<@project>`):
  notifications go only to the one person the app adds.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from nippo.links import backlog_base, chat_url, issue_url
from nippo.sources import ICT, ISSUE_KEY, call

Tools = tuple[dict[str, Any], dict[str, Any]]  # (chat tools, backlog tools) by name
OpenTools = Callable[[], Awaitable[Tools]]

# channel → (label, who can read it); the draft prompt and the send card use the same words
CHANNELS = {
    "backlog": ("Comment vào ticket Backlog", "Mọi người xem được ticket đều đọc được, có thể cả khách hàng."),
    "chat_dm": ("Tin nhắn riêng Google Chat", "Chỉ người nhận đọc được."),
}
AUDIENCE = {
    "backlog": ("a comment on Backlog issue {task}. Everyone who can open the ticket reads it, possibly the "
                "customer: keep it neutral and factual about this task only, name nobody else, blame nobody. "
                "Backlog notifies {name} separately."),
    "chat_dm": "a private Google Chat direct message to {name}.",
}
MAX_BODY = 4000
LOOKUP_TIMEOUT, SEND_TIMEOUT = 30, 60  # seconds; a send that times out is "unknown", never retried
LIVE_SEND = 600  # a "sending" claim this young, by a live process, may still finish: no reconcile meanwhile
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Tag-like text (<chat-user/>, <@U1>, <@project>, <b>) and broadcast mentions. "< 3 ngày" stays allowed.
_MARKUP = re.compile(r"<\s*[@/!A-Za-z]|\busers/|(?<![\w.])@(?:all|here|channel|project|everyone)\b", re.I)


class NotSent(Exception):
    """Nothing was sent: a refusal (stale form, bad body, no destination) or a failure before the send call."""

    def __init__(self, msg: str, failed: bool = False) -> None:
        super().__init__(msg)
        self.failed = failed


class Unknown(Exception):
    """The send call started but did not clearly succeed: the message may or may not be out."""


def valid_email(s: str) -> bool:
    return bool(_EMAIL.fullmatch(s or ""))


def default_channel(task: dict) -> str:
    """The plan's `channel`, else a Backlog comment for a Backlog issue, else a private message."""
    if task.get("channel") in CHANNELS:
        return task["channel"]
    return "backlog" if ISSUE_KEY.fullmatch(task["id"]) else "chat_dm"


def missing(channel: str, task: dict) -> str:
    """Why this task cannot be sent on this channel ("" = it can)."""
    c = task.get("contact") or {}
    if channel == "backlog":
        if not ISSUE_KEY.fullmatch(task["id"]):
            return "mã việc không phải issue Backlog"
        if not isinstance(c.get("backlog_id"), int):
            return "chưa chọn tài khoản Backlog của người nhận"
        return ""
    if channel == "chat_dm":
        return "" if valid_email(c.get("email", "")) else "kế hoạch chưa có email người nhận"
    return "kênh không hợp lệ"


def body_problem(body: str) -> str:
    """Why this body may not be sent ("" = fine). Checked before approval (shown) and again at send."""
    if not body.strip():
        return "nội dung trống"
    if len(body) > MAX_BODY:
        return f"nội dung dài quá {MAX_BODY} ký tự"
    if m := _MARKUP.search(body):
        return f"nội dung có cú pháp tag/markup ({m.group().strip()}…): chỉ app được báo cho người nhận"
    return ""


def audience(channel: str, task: dict) -> str:
    name = (task.get("contact") or {}).get("name", "")
    return AUDIENCE.get(channel, AUDIENCE["chat_dm"]).format(task=task["id"], name=name)


# ---------- approval record and ledger (outbox/<day>/) ----------

def _digest(rec: dict) -> str:
    keys = ("approval_id", "day", "task_id", "channel", "contact", "body")
    return hashlib.sha256(json.dumps({k: rec[k] for k in keys}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def write_approval(folder: Path, day: date, task: dict, channel: str, subject: str, body: str) -> Path:
    """Record exactly what the human approved, for `send`. Replaced only together with a newly written draft file."""
    c = task.get("contact") or {}
    rec = {"approval_id": secrets.token_hex(8), "day": day.isoformat(), "task_id": task["id"], "channel": channel,
           "contact": {k: c[k] for k in ("name", "email", "backlog_id", "lang") if k in c},
           "subject": subject, "body": body, "approved_at": datetime.now(ICT).isoformat(timespec="seconds")}
    rec["sha256"] = _digest(rec)
    path, tmp = folder / f'{task["id"]}.approved.json', folder / f'.{task["id"]}.approved.tmp'
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _ledger(folder: Path, task_id: str) -> Path:
    return folder / f"{task_id}.send.json"


def approvals(root: Path, day: date) -> list[dict]:
    """The day's approved drafts, each with its send state: none / sending / sent / unknown (and `bad` if tampered)."""
    folder, out = root / "outbox" / day.isoformat(), []
    for p in sorted(folder.glob("*.approved.json")) if folder.is_dir() else []:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            ok = (rec.get("sha256") == _digest(rec) and p.name == f'{rec["task_id"]}.approved.json'
                  and rec["day"] == day.isoformat() and isinstance(rec["contact"], dict) and isinstance(rec["body"], str))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        out.append({**rec, "bad": not ok, "send": read_ledger(folder, rec["task_id"])})
    return out


def read_ledger(folder: Path, task_id: str) -> dict:
    p = _ledger(folder, task_id)
    if not p.exists():
        return {}
    try:
        led = json.loads(p.read_text(encoding="utf-8"))
        return led if isinstance(led, dict) and led.get("state") in ("sending", "sent", "unknown") else {"state": "unknown"}
    except (OSError, ValueError):
        return {"state": "unknown", "error": "sổ gửi bị hỏng"}


def _claim(folder: Path, rec: dict, dest: dict) -> None:
    """Exclusive and durable before any send call: a second press, tab or process gets FileExistsError."""
    led = {"state": "sending", "approval_id": rec["approval_id"], "channel": rec["channel"], "dest": dest,
           "at": datetime.now(ICT).isoformat(timespec="seconds"), "pid": os.getpid(), "started": time.time()}
    fd = os.open(_ledger(folder, rec["task_id"]), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(led, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())


def _finish(folder: Path, task_id: str, **change: Any) -> None:
    p = _ledger(folder, task_id)
    led = {**read_ledger(folder, task_id), **change, "at": datetime.now(ICT).isoformat(timespec="seconds")}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def live(led: dict) -> bool:
    """A send another process (or this one) started recently and may still be running: wait, do not reconcile."""
    if led.get("state") != "sending" or not isinstance(led.get("pid"), int):
        return False
    try:
        os.kill(led["pid"], 0)
    except ProcessLookupError:
        return False
    except OSError:  # exists, owned by someone else
        pass
    return time.time() - float(led.get("started") or 0) < LIVE_SEND


def reconcile(root: Path, day: date, task_id: str, verdict: str) -> str:
    """After an unknown outcome, the human checked the channel: mark it sent, or allow one more send."""
    folder = root / "outbox" / day.isoformat()
    rec = next((r for r in approvals(root, day) if r["task_id"] == task_id), None)  # also: task_id is no path
    led = read_ledger(folder, task_id) if rec else {}
    if led.get("state") not in ("unknown", "sending"):
        raise NotSent("Bản này không ở trạng thái “không rõ”; không làm gì.")
    if live(led):
        raise NotSent("Đang gửi (có thể ở một cửa sổ nippo web khác); chờ vài phút rồi xem lại.")
    if verdict == "sent":
        _finish(folder, task_id, state="sent", manual=True)
        return f"Đã đánh dấu {task_id} là đã gửi (bạn xác nhận)."
    if verdict == "retry":  # keep the old attempt for the record
        stamp = f'{led.get("approval_id", "x")}.{time.time_ns()}'
        os.replace(_ledger(folder, task_id), folder / f"{task_id}.send.{stamp}.json")
        return f"Đã mở lại {task_id}: có thể bấm Gửi lần nữa."
    raise NotSent("Thao tác không hợp lệ.")


def replace_unsent(folder: Path, task_id: str) -> bool:
    """A new approval for a task whose earlier one was never sent: archive the old pair; refuse once a send started."""
    if _ledger(folder, task_id).exists():
        return False
    stamp = time.time_ns()
    for suffix in (".md", ".approved.json"):
        old = folder / f"{task_id}{suffix}"
        if old.exists():
            os.replace(old, folder / f"{task_id}.old.{stamp}{suffix}")
    return True


# ---------- the send itself ----------

def _receipt(channel: str, res: Any, task_id: str) -> dict:
    """The created comment/message id, or {} if the answer does not show one (then the outcome is unknown)."""
    if not isinstance(res, dict):
        return {}
    if channel == "backlog":
        cid = res.get("id")
        return {"id": cid, "url": issue_url(f"{task_id}#c{cid}", backlog_base())} if isinstance(cid, int) else {}
    mid = res.get("name") or res.get("messageId") or (res.get("message") or {}).get("name")
    return {"id": mid, "url": chat_url(mid)} if isinstance(mid, str) and mid else {}


def _fits(tool: Any, args: dict) -> bool:
    """The write tool really takes these argument names (a dropped notifiedUserId would notify nobody)."""
    schema = getattr(tool, "args_schema", None)
    if schema is not None and not isinstance(schema, dict):
        schema = schema.model_json_schema()
    props = (schema or {}).get("properties") or {}
    return bool(props) and set(args) <= set(props)


async def _read(tool: Any, args: dict) -> Any:
    return await asyncio.wait_for(call(tool, args), LOOKUP_TIMEOUT)


async def _resolve(rec: dict, chat: dict, bl: dict) -> tuple[Any, dict, dict]:
    """Read-only lookups that turn the approved contact into exact tool arguments; refuse on any doubt."""
    tool, args, dest = await _destination(rec, chat, bl)
    if not _fits(tool, args):
        raise NotSent(f"Tool {getattr(tool, 'name', '?')} của M-HUB không nhận đúng tham số {sorted(args)}: chưa gửi.",
                      failed=True)
    return tool, args, dest


async def _destination(rec: dict, chat: dict, bl: dict) -> tuple[Any, dict, dict]:
    c = rec["contact"]
    if rec["channel"] == "backlog":
        users = await _read(bl["get_project_users"], {"projectKey": rec["task_id"].rsplit("-", 1)[0]})
        match = [u for u in users or [] if isinstance(u, dict) and u.get("id") == c["backlog_id"]]
        if len(match) != 1:
            raise NotSent(f'Tài khoản Backlog id {c["backlog_id"]} không có trong dự án {rec["task_id"]}: chưa gửi.')
        args = {"issueKey": rec["task_id"], "content": rec["body"], "notifiedUserId": [c["backlog_id"]]}
        return bl["add_issue_comment"], args, {"issue": rec["task_id"], "notify": match[0].get("name", "")}
    res = await _read(chat["search_conversations"], {"participants": [c["email"]]})
    dms = [x for x in (res or {}).get("conversations", [])
           if x.get("conversationType") == "DIRECT_MESSAGE" and str(x.get("conversationId", "")).startswith("spaces/")]
    if len(dms) != 1:
        raise NotSent(f'Tìm thấy {len(dms)} cuộc trò chuyện riêng với {c["email"]} (cần đúng 1): chưa gửi. '
                      "Nếu chưa từng nhắn với người này, hãy mở chat với họ một lần trên Google Chat.")
    space = dms[0]["conversationId"]
    # the DM must really be me + this email: a loose search must not pick someone else
    got = await _read(chat["list_memberships"], {"conversationId": space})
    people = [m.get("member") or {} for m in (got or {}).get("memberships", []) if isinstance(m, dict)]
    emails = {str(m.get("email", "")).lower() for m in people if m.get("userType", "HUMAN") == "HUMAN"}
    if len(people) != 2 or len(emails) != 2 or c["email"].lower() not in emails:
        raise NotSent(f'Cuộc trò chuyện tìm được không phải DM riêng với {c["email"]}: chưa gửi.')
    return chat["send_message"], {"conversationId": space, "messageText": rec["body"]}, \
        {"space": space, "name": dms[0].get("displayName", "")}


async def _send(folder: Path, rec: dict, open_tools: OpenTools, say: Callable[[str], None]) -> str:
    try:
        chat, bl = await open_tools()
        say("Đang kiểm tra nơi nhận (chỉ đọc)…")
        tool, args, dest = await _resolve(rec, chat, bl)
    except NotSent:
        raise
    except Exception as exc:  # noqa: BLE001 - network / M-HUB before any send call: nothing went out
        raise NotSent(f"Chưa gửi: không kết nối được M-HUB ({type(exc).__name__}). Thử lại sau.", failed=True) from exc
    try:
        _claim(folder, rec, dest)
    except FileExistsError as exc:
        raise NotSent("Bản này đã được gửi hoặc đang gửi; không gửi lần nữa.") from exc
    say(f'Đang gửi ({CHANNELS[rec["channel"]][0]})…')
    try:
        res = await asyncio.wait_for(call(tool, args), SEND_TIMEOUT)
    except (Exception, asyncio.CancelledError) as exc:  # timeout, cancel, tool error: it may still be out
        _finish(folder, rec["task_id"], state="unknown", error=type(exc).__name__)
        raise Unknown(f"Không rõ đã gửi chưa ({type(exc).__name__}). Hãy kiểm tra trên "
                      f'{CHANNELS[rec["channel"]][0]} trước khi làm gì tiếp.') from exc
    receipt = _receipt(rec["channel"], res, rec["task_id"])
    if not receipt:
        _finish(folder, rec["task_id"], state="unknown", error="không đọc được mã tin/comment trong kết quả")
        raise Unknown("M-HUB trả lời nhưng không có mã tin/comment: không rõ đã gửi chưa. Hãy kiểm tra.")
    _finish(folder, rec["task_id"], state="sent", receipt=receipt)
    return f'Đã gửi {rec["task_id"]}: {CHANNELS[rec["channel"]][0]}.'


def send(root: Path, day: date, form: dict[str, str], open_tools: OpenTools,
         say: Callable[[str], None] = lambda _: None) -> str:
    """Send the approved draft the page showed (bound by approval_id). Raises NotSent or Unknown; returns a message."""
    folder = root / "outbox" / day.isoformat()
    rec = next((r for r in approvals(root, day) if r["task_id"] == form.get("task_id")), None)
    if rec is None or rec["approval_id"] != form.get("approval_id"):
        raise NotSent("Bản đã duyệt này không còn (đã có bản mới hoặc đã xóa). Không gửi; hãy xem lại.")
    if rec["bad"]:
        raise NotSent("File duyệt đã bị sửa sau khi duyệt: không gửi. Hãy duyệt lại.")
    if rec["send"]:
        raise NotSent("Bản này đã được gửi hoặc đang ở trạng thái không rõ; không gửi lần nữa.")
    task = {"id": rec["task_id"], "contact": rec["contact"]}
    if why := missing(rec["channel"], task) or body_problem(rec["body"]):
        raise NotSent(f"Không gửi: {why}.")
    return asyncio.run(_send(folder, rec, open_tools, say))
