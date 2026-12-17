"""Who a follow-up goes to, when the plan names nobody: the human picks; the app only suggests.

Suggestion = the latest author (not me) of the row's verified evidence: a hint, since a verified quote can be a
manager saying "X is on leave". Choices come from the day's cache: chat senders (name + email, for a private
message) and Backlog project members (numeric id + name; Backlog does not show other people's emails).
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

from nippo.delivery import CHANNELS, valid_email
from nippo.graph import one_line

MAX_NAME = 80


def _read(root: Path, day: date, name: str) -> object:
    try:
        return json.loads((root / "data" / day.isoformat() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def members(root: Path, day: date, task_id: str) -> list[dict]:
    """Backlog members {id, name} of the task's project, as cached by fetch (empty for older caches)."""
    bl = _read(root, day, "backlog.json")
    got = (bl or {}).get("members", {}).get(task_id.rsplit("-", 1)[0], []) if isinstance(bl, dict) else []
    return [m for m in got if isinstance(m, dict) and isinstance(m.get("id"), int)]


def senders(root: Path, day: date) -> list[tuple[str, str]]:
    """(name, email) of everyone who wrote in the day's chat, except me."""
    bl, chat = _read(root, day, "backlog.json"), _read(root, day, "chat.json")
    me = ((bl or {}).get("me") or {}).get("mailAddress", "") if isinstance(bl, dict) else ""
    seen: dict[str, str] = {}
    for m in chat if isinstance(chat, list) else []:
        email = m.get("sender_email", "")
        if valid_email(email) and email.lower() != me.lower():
            seen.setdefault(email.lower(), m.get("sender", ""))
    return sorted(((n, e) for e, n in seen.items()), key=lambda p: p[0].lower())


def suggest(root: Path, day: date, row: dict) -> dict:
    """Prefill for the picker: the plan contact if any, else the latest evidence author who is not me."""
    if (c := row["task"].get("contact")) and c.get("name"):
        return dict(c)
    bl, chat = _read(root, day, "backlog.json") or {}, _read(root, day, "chat.json") or []
    me = (bl.get("me") or {}) if isinstance(bl, dict) else {}
    by_id = {m["id"]: m for m in chat if isinstance(m, dict) and "id" in m}
    comments = {c["id"]: c for i in (bl.get("issues", []) if isinstance(bl, dict) else []) for c in i.get("comments", [])}
    picks = []
    for e in row.get("evidence", []):
        if (m := by_id.get(e["id"])) and m.get("sender_email", "").lower() != me.get("mailAddress", "").lower():
            picks.append((m["time"], m.get("sender", ""), m.get("sender_email", "")))
        elif (c := comments.get(e["id"])) and c.get("author") != me.get("name"):
            picks.append((c["time"], c.get("author", ""), ""))
    if not picks:
        return {}
    _, name, email = max(picks)
    same = [m for m in members(root, day, row["task"]["id"]) if m["name"].casefold() == name.casefold()]
    return {"name": name, "email": email, **({"backlog_id": same[0]["id"]} if len(same) == 1 else {})}


def parse(form: dict[str, str], known: list[dict]) -> tuple[dict, str]:
    """The contact a human typed/picked, or the reason it is refused."""
    name, email, lang = one_line(form.get("name", "")), form.get("email", "").strip(), form.get("lang", "vi")
    if not name or len(name) > MAX_NAME:
        return {}, "Cần tên người nhận (tối đa 80 ký tự)."
    if email and not valid_email(email):
        return {}, "Email không hợp lệ."
    if lang not in ("vi", "ja"):
        return {}, "Ngôn ngữ không hợp lệ."
    contact: dict = {"name": name, "lang": lang, **({"email": email} if email else {})}
    raw = form.get("backlog_id", "").strip()
    if raw:
        if not raw.isdigit() or (known and int(raw) not in {m["id"] for m in known}):
            return {}, "Tài khoản Backlog không có trong danh sách thành viên dự án."
        contact["backlog_id"] = int(raw)
    return contact, ""


def save(root: Path, day: date, task_id: str, contact: dict, channel: str) -> bool:
    """Write the contact (and channel) into plans/<day>.json for this task only; whole file or nothing."""
    path = root / "plans" / f"{day.isoformat()}.json"
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    task = next((t for t in plan.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        return False
    task["contact"] = contact
    if channel in CHANNELS:
        task["channel"] = channel
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return True
