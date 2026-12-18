"""Fetch one day of evidence from M-HUB MCP (Google Chat + Backlog) and search it locally."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from langchain_core.tools import ToolException

logger = logging.getLogger(__name__)

ICT = timezone(timedelta(hours=7))
MHUB_URL = "https://hub.migurei.ai/mcp"
MAX_TEXT = 800
MAX_THREADS = 15
MAX_ISSUES = 15
KEEP_CHANGE_FIELDS = {"status", "assigner", "resolution", "milestone", "limitDate", "parentIssue"}
# Credentials: the words (in any language a member types) and the shapes of a header or a key. "mat khau" covers the
# Vietnamese typed without marks; "Authorization:" and "Bearer x" the HTTP header pasted from a tool.
_SECRET = re.compile(r"(?i)\bpw\b|\bpwd\b|password|passwd|mật khẩu|\bmat ?khau\b|パスワード|api[_ -]?key|token|secret"
                     r"|\bbearer\s+\S|authorization\s*[:=]|\b(?:sk|hub|ghp|xox[abp])[-_][A-Za-z0-9]{8,}")
_TOKEN = re.compile(r"[\w\-.]{2,}", re.UNICODE)
# ASCII edges instead of \b: a key written straight before Japanese ("PRJ-22はなぜ") is still a key.
ISSUE_KEY = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]+-\d+(?![A-Za-z0-9_])")


def has_secret(text: str | None) -> bool:
    """The text mentions or holds a credential."""
    return bool(_SECRET.search(text or ""))


def redact(text: str | None, *, limit: int | None = MAX_TEXT) -> str:
    """Drop the whole field if it mentions credentials (values often sit on the next line); cap length."""
    text = (text or "").strip()
    return "[đã che: nội dung có thông tin đăng nhập]" if _SECRET.search(text) else text[:limit]


def to_ict(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ICT)


def day_window(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, datetime.min.time(), ICT)
    return start, start + timedelta(days=1)


def parse_mcp(result: Any) -> Any:
    """MCP tool results arrive as str, content blocks, or (content, artifact); return JSON."""
    if isinstance(result, tuple):
        result = result[0]
    if isinstance(result, list):
        result = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in result)
    if isinstance(result, str):
        return json.JSONDecoder().raw_decode(result.strip())[0]
    return result


async def call(tool: Any, args: dict) -> Any:
    """Invoke an MCP tool via a ToolCall envelope so errors and structured content are not lost."""
    msg = await tool.ainvoke({"type": "tool_call", "id": "fetch", "name": tool.name, "args": args})
    if getattr(msg, "status", "success") == "error":
        raise ToolException(f"{tool.name}: {msg.content}")
    artifact = getattr(msg, "artifact", None)
    structured = artifact.get("structured_content") if isinstance(artifact, dict) else None
    return structured if structured is not None else parse_mcp(msg.content)


def norm_chat(m: dict) -> dict:
    return {
        "id": m["messageId"],
        "time": to_ict(m["createTime"]).isoformat(timespec="seconds"),
        "thread": m.get("threadId", ""),
        "sender": m.get("sender", {}).get("displayName", ""),
        "sender_email": m.get("sender", {}).get("email", ""),  # offered when the human picks a follow-up contact
        "text": redact(m.get("plaintextBody")),
    }


def norm_issue(it: dict, comments: list[dict], day: date) -> dict:
    """Keep issue state + comments from yesterday/today. Description is never stored."""
    start, end = day_window(day)
    recent = []
    for c in comments:
        t = to_ict(c["created"])
        if not (start - timedelta(days=1) <= t < end):
            continue
        changes = [
            redact(f'{x.get("field")}: {x.get("originalValue")} -> {x.get("newValue")}')
            for x in c.get("changeLog") or []
            if x.get("field") in KEEP_CHANGE_FIELDS
        ]
        edited_later = to_ict(c.get("updated") or c["created"]) >= end  # body may hold future info
        if c.get("content") or changes:
            recent.append({
                "id": f'{it["issueKey"]}#c{c["id"]}',
                "time": t.isoformat(timespec="seconds"),
                "author": c.get("createdUser", {}).get("name", ""),
                "text": "(đã sửa sau ngày báo cáo)" if edited_later else redact(c.get("content")),
                "changes": changes,
            })
    milestones = it.get("milestone") or []
    updated = to_ict(it["updated"])
    return {
        "key": it["issueKey"],
        "summary": redact(it["summary"]),
        # fetching a past day: today's status would leak future evidence, so hide it
        "status": it["status"]["name"] if updated < end else "(đã đổi sau ngày báo cáo)",
        "assignee": (it.get("assignee") or {}).get("name", ""),
        "reporter": (it.get("createdUser") or {}).get("name", ""),
        "start": (it.get("startDate") or "")[:10],
        "due": (it.get("dueDate") or (milestones[0].get("releaseDueDate") if milestones else "") or "")[:10],
        "updated": updated.isoformat(timespec="seconds"),
        "comments": recent,
    }


@dataclass(frozen=True)
class DayCache:
    """One day of evidence on disk: data/<date>/{chat,backlog}.json and optional extra_*.json."""

    day: date
    me: dict
    chat: list[dict]
    issues: dict[str, dict]
    members: dict[str, list[dict]] = field(default_factory=dict)  # project key → [{id, name}] (Backlog hides emails)

    @classmethod
    def load(cls, root: Path, day: date) -> "DayCache":
        folder = root / "data" / day.isoformat()
        backlog = json.loads((folder / "backlog.json").read_text(encoding="utf-8"))
        chat = json.loads((folder / "chat.json").read_text(encoding="utf-8"))
        for extra in sorted(folder.glob("extra_*.json")):  # additional evidence received after the initial fetch
            chat += json.loads(extra.read_text(encoding="utf-8"))
        # redact again on load: second layer for caches written by older code or edited by hand
        chat = [{**m, "text": redact(m["text"])} for m in chat]
        issues = {i["key"]: {**i, "summary": redact(i["summary"]),
                             "comments": [{**c, "text": redact(c["text"])} for c in i["comments"]]}
                  for i in backlog["issues"]}
        return cls(day, backlog["me"], chat, issues, backlog.get("members", {}))

    def thread_keys(self, thread: str) -> set[str]:
        """Issue keys mentioned anywhere in a chat thread."""
        return {k for m in self.chat if thread and m["thread"] == thread for k in ISSUE_KEY.findall(m["text"])}

    def search_chat(self, query: str, limit: int = 12) -> list[dict]:
        """Keyword match, then pull the rest of each matching thread (replies rarely repeat the issue key)."""
        terms = {t.lower() for t in _TOKEN.findall(query)}
        hits = [m for m in self.chat if any(t in m["text"].lower() for t in terms)]
        threads = {m["thread"] for m in hits if m["thread"]}
        scored = {m["id"]: sum(t in m["text"].lower() for t in terms) for m in hits}
        related = [m for m in self.chat if m["thread"] in threads or m["id"] in scored]
        related.sort(key=lambda m: (scored.get(m["id"], 0), m["time"]), reverse=True)  # best, then newest
        return sorted(related[:limit], key=lambda m: m["time"])

    def senders(self) -> set[str]:
        names = {m["sender"] for m in self.chat}
        for it in self.issues.values():
            names |= {it["assignee"], it["reporter"]} | {c["author"] for c in it["comments"]}
        return {n for n in names if n}


async def _search_all(chat_tools: dict, params: dict, pages: int = 3) -> list[dict]:
    out, token = [], None
    for _ in range(pages):
        args: dict[str, Any] = {"searchParameters": params, "pageSize": 100}
        if token:
            args["pageToken"] = token
        res = await call(chat_tools["search_messages"], args)
        out += res.get("messages", [])
        token = res.get("nextPageToken")
        if not token:
            break
    return out


async def _fetch_chat(chat_tools: dict, my_email: str, day: date, issue_keys: list[str]) -> list[dict]:
    start, end = day_window(day)
    start -= timedelta(days=1)  # keep yesterday so thread roots (often holding the issue key) stay linked
    utc = {"startTime": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
           "endTime": end.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
    raw = await _search_all(chat_tools, {**utc, "sender": my_email})
    raw += await _search_all(chat_tools, {**utc, "mentionsMe": True})
    for key in issue_keys:
        raw += await _search_all(chat_tools, {**utc, "keywords": [key]}, pages=1)
    my_threads = [m["threadId"] for m in raw if m.get("threadId") and m.get("sender", {}).get("email") == my_email]
    for thread in list(dict.fromkeys(my_threads))[:MAX_THREADS]:
        args = {"conversationId": thread.split("/threads/")[0], "threadId": thread,
                "startTime": utc["startTime"], "pageSize": 50}
        raw += (await call(chat_tools["list_messages"], args)).get("messages", [])
    seen: dict[str, dict] = {}
    for m in raw:
        n = norm_chat(m)
        if n["id"] not in seen and start <= datetime.fromisoformat(n["time"]) < end:
            seen[n["id"]] = n
    return sorted(seen.values(), key=lambda m: m["time"])


async def _candidate_keys(bl: dict, me: dict, day: date) -> list[str]:
    """Issues assigned to me (open/in progress/resolved) plus issues I touched in the 7 days up to `day`."""
    assigned = await call(bl["get_issues"],
                          {"assigneeId": [me["id"]], "statusId": [1, 2, 3], "count": 30, "sort": "updated", "order": "desc"})
    acts = await call(bl["get_user_recent_updates"], {"userId": me["id"], "count": 50})
    start, end = day_window(day)
    touched = [f'{a["project"]["projectKey"]}-{a["content"]["key_id"]}' for a in acts
               if (a.get("content") or {}).get("key_id") and start - timedelta(days=7) <= to_ict(a["created"]) < end]
    return [i["issueKey"] for i in assigned] + touched


async def _fetch_issues(bl: dict, keys: list[str], planned: set[str], day: date) -> list[dict]:
    """Planned keys come first and are kept even if Closed (closing is exactly what the report must see)."""
    issues = []
    for key in keys[:MAX_ISSUES + len(planned)]:
        try:
            it = await call(bl["get_issue"], {"issueKey": key})
        except (ToolException, ValueError) as exc:  # a key seen in chat may be in a project I cannot read
            logger.warning("Skip %s: %s", key, exc)
            continue
        if it["status"]["name"] == "Closed" and key not in planned:
            continue
        comments = await call(bl["get_issue_comments"], {"issueKey": key, "count": 20, "order": "desc"})
        issues.append(norm_issue(it, comments, day))
    return issues


async def mhub_tools(api_key: str) -> tuple[dict, dict]:
    """M-HUB MCP tools by name: (Google Chat, Backlog). fetch uses read tools only; delivery.py adds the two writes."""
    from langchain_mcp_adapters.client import MultiServerMCPClient

    headers = {"x-api-key": api_key}
    client = MultiServerMCPClient({
        "chat": {"transport": "streamable_http", "url": f"{MHUB_URL}/google-chat", "headers": headers},
        "backlog": {"transport": "streamable_http", "url": f"{MHUB_URL}/backlog", "headers": headers},
    })
    chat_tools = {t.name: t for t in await client.get_tools(server_name="chat")}
    bl_tools = {t.name: t for t in await client.get_tools(server_name="backlog")}
    return chat_tools, bl_tools


async def _members(bl: dict, issues: list[dict]) -> dict[str, list[dict]]:
    """Project members as {id, name} only, so a human can pick whom a Backlog comment notifies."""
    out: dict[str, list[dict]] = {}
    for project in sorted({i["key"].rsplit("-", 1)[0] for i in issues}):
        try:  # optional: a failure here must not stop the day's fetch
            users = await call(bl["get_project_users"], {"projectKey": project})
            out[project] = [{"id": u["id"], "name": str(u.get("name", ""))} for u in users or []
                            if isinstance(u, dict) and isinstance(u.get("id"), int)]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Skip members of %s: %s", project, exc)
    return out


async def fetch_day(root: Path, day: date, api_key: str, planned: list[str]) -> Path:
    """Pull one day from M-HUB MCP (read-only tools only) and write data/<date>/."""
    chat_tools, bl_tools = await mhub_tools(api_key)
    me = await call(bl_tools["get_myself"], {})
    planned_keys = [k for k in planned if ISSUE_KEY.fullmatch(k)]
    keys = list(dict.fromkeys(planned_keys + await _candidate_keys(bl_tools, me, day)))
    chat = await _fetch_chat(chat_tools, me["mailAddress"], day, keys)
    keys += [k for m in chat for k in ISSUE_KEY.findall(m["text"]) if k not in keys]
    issues = await _fetch_issues(bl_tools, keys, set(planned_keys), day)
    return write_day(root, day, me, chat, issues, await _members(bl_tools, issues))


def write_day(root: Path, day: date, me: dict, chat: list[dict], issues: list[dict],
              members: dict[str, list[dict]] | None = None) -> Path:
    folder = root / "data" / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"id": me["id"], "name": me["name"], "mailAddress": me["mailAddress"]}
    (folder / "backlog.json").write_text(
        json.dumps({"me": meta, "issues": issues, "members": members or {}}, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "chat.json").write_text(json.dumps(chat, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Saved %d chat messages, %d issues into %s", len(chat), len(issues), folder)
    return folder
