"""Google Chat for the review's `investigate` answers: read tools only, pulled as little as a fresh answer allows.

Checked on M-HUB (2026-12-15, read-only): list_messages returns newest first; search_messages ANDs its keywords and
does not fold Vietnamese marks ("chinh ta" finds nothing where "chính tả" does); a project thread usually starts with
"[KEY](url) title"; a sender carries an email; a mention is <chat-user data-user="users/ID"></chat-user>.

Pulling less, without going stale:
- a result is reused for at most FRESH seconds, so an answer always sees messages at most that old;
- one question spends at most BUDGET calls, the whole process at most PER_MIN calls a minute; past either, retrieval
  stops and the answer says it is partial (never "nothing found");
- the space list changes rarely: kept SPACES_TTL seconds.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from nippo.sources import ICT, has_secret, redact

ChatReader = Callable[[str, dict], Awaitable[Any]]
CHAT_TOOLS = frozenset({"search_messages", "list_messages", "search_conversations"})
FRESH, SPACES_TTL, BUDGET, PER_MIN, TIMEOUT = 60, 3600, 6, 20, 30
LOOKBACK_DAYS = 90
MAX_TEXT, MAX_LABEL, MAX_CACHE, PAGE = 600, 80, 200, 50

_MENTION = re.compile(r'<chat-user\b[^>]*?data-user="(users/[^"]+)"[^>]*>(.*?)</chat-user>', re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"</?chat-[a-z]+\b[^>]*>", re.IGNORECASE)
_USER_ID = re.compile(r"\busers/[A-Za-z0-9]+")
_MDLINK = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
_URL = re.compile(r"<?(?:https?://|www\.)[^\s>)]+>?", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


class ChatLimit(RuntimeError):
    """Retrieval stopped before it was complete: 'budget', 'rate' or 'down'."""

    def __init__(self, why: str, detail: str = "") -> None:
        super().__init__(f"{why}: {detail}" if detail else why)
        self.why = why


@dataclass
class Spend:
    """What one question cost: real calls, answers reused from the cache, why retrieval stopped (if it did), and when
    the oldest message result it used was fetched (what the answer can honestly call "checked at")."""

    budget: int = BUDGET
    calls: int = 0
    reused: int = 0
    stopped: str = ""
    oldest: float | None = None


@dataclass(frozen=True)
class Page:
    """Messages of one call, already projected and credential-free; `more`: the service had more than one page."""

    msgs: list[dict]
    more: bool


@dataclass(frozen=True)
class Msg:
    id: str
    thread: str
    space: str
    time: str      # ISO, ICT
    sender: str    # display name, cleaned (never an email)
    text: str      # cleaned: no URL, no email, mentions as @Name
    root: bool


def _plain(text: str) -> str:
    """Formatting off first (so "a@**x.com**" is an email again), then URLs and emails out."""
    text = _MDLINK.sub(lambda m: m.group(1), text).replace("**", "").replace("\\_", "_").replace("`", "")
    return _EMAIL.sub("[email]", _URL.sub("[link]", text))


def label(text: Any) -> str:
    """A sender or space name as shown to the model and on the page: one line, no URL, no email."""
    return " ".join(_plain(str(text or "")).split())[:MAX_LABEL] or "?"


def clean(text: str, names: dict[str, str]) -> str:
    def who(m: re.Match) -> str:
        inner = " ".join(_plain(m.group(2)).split()).lstrip("@")[:MAX_LABEL]
        return "@" + (names.get(m.group(1)) or inner or "ai đó")

    text = _MENTION.sub(who, text or "")
    text = _USER_ID.sub("ai đó", _TAG.sub("", text))
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", _plain(text)).strip()
    return redact(text)[:MAX_TEXT]


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)).astimezone(ICT)
    except ValueError:
        return None


def project(res: Any) -> Page:
    """Keep only what the answer needs. A message that mentions credentials is dropped whole, before it can be
    cached, ranked or cited; a malformed one is skipped; an error envelope is 'down', never an empty result."""
    if not isinstance(res, dict) or "error" in res or not isinstance(res.get("messages", []), list):
        raise ChatLimit("down", "câu trả lời không đúng dạng")
    out = []
    for m in res.get("messages", []):
        if not isinstance(m, dict):
            continue
        mid, body, sender = str(m.get("messageId") or ""), str(m.get("plaintextBody") or ""), m.get("sender") or {}
        at = _when(m.get("createTime"))
        if "/messages/" not in mid or at is None or not isinstance(sender, dict) or has_secret(body):
            continue
        out.append({"messageId": mid, "threadId": str(m.get("threadId") or mid), "createTime": at.isoformat(),
                    "threadedReply": bool(m.get("threadedReply")), "plaintextBody": body,
                    "sender": {"displayName": label(sender.get("displayName")), "userId": str(sender.get("userId") or "")}})
    return Page(out, bool(res.get("nextPageToken")))


def to_msgs(raw: list[dict], names: dict[str, str]) -> list[Msg]:
    """Projected messages (see `project`) → Msg."""
    return [Msg(id=m["messageId"], thread=m["threadId"], space=m["messageId"].split("/messages/")[0],
                time=datetime.fromisoformat(m["createTime"]).astimezone(ICT).isoformat(timespec="seconds"),
                sender=m["sender"]["displayName"], text=clean(m["plaintextBody"], names), root=not m["threadedReply"])
            for m in raw]


def names_of(raw: list[dict]) -> dict[str, str]:
    """userId → display name, from the senders we already read (a mention of someone who never wrote stays '@ai đó')."""
    return {m["sender"]["userId"]: m["sender"]["displayName"] for m in raw if m["sender"]["userId"]}


def _spaces(res: Any) -> dict[str, str]:
    if not isinstance(res, dict) or "error" in res or not isinstance(res.get("conversations", []), list):
        raise ChatLimit("down", "câu trả lời không đúng dạng")
    return {str(c["conversationId"]): label(c.get("displayName")) for c in res.get("conversations", [])
            if isinstance(c, dict) and c.get("conversationId") and c.get("conversationType") == "NAMED_SPACE"}


@dataclass
class ChatSource:
    """The only door to Google Chat here. One instance per site, shared by every question (that is the cache)."""

    open_reader: Callable[[], Awaitable[ChatReader]]
    now: Callable[[], float] = time.time
    fresh: float = FRESH
    per_min: int = PER_MIN
    learned_user_id: str | None = field(default=None, init=False, repr=False)
    _read: ChatReader | None = None
    _cache: dict[tuple[Callable, str, str], tuple[float, float, Any]] = field(default_factory=dict)  # key → (fetched at, ttl, projected)
    _calls: deque[float] = field(default_factory=deque)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    async def _call(self, name: str, args: dict, spend: Spend, shape: Callable[[Any], Any], ttl: float | None = None) -> Any:
        if name not in CHAT_TOOLS:
            raise PermissionError(name)
        key = (shape, name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        now = self.now()
        data = name != "search_conversations"
        with self._lock:
            hit = self._cache.get(key) if ttl != 0 else None
            if hit and now - hit[0] < hit[1]:
                spend.reused += 1
                if data:
                    spend.oldest = min(spend.oldest or hit[0], hit[0])
                return hit[2]
            if spend.calls >= spend.budget:
                raise ChatLimit("budget", f"{spend.budget} lượt/câu hỏi")
            while self._calls and now - self._calls[0] >= 60:
                self._calls.popleft()
            if len(self._calls) >= self.per_min:
                raise ChatLimit("rate", f"{self.per_min} lượt/phút")
            self._calls.append(now)
            spend.calls += 1
        try:
            if self._read is None:
                self._read = await asyncio.wait_for(self.open_reader(), TIMEOUT)
            out = shape(await asyncio.wait_for(self._read(name, args), TIMEOUT))
        except TimeoutError:
            raise ChatLimit("timeout" if ttl == 0 else "down") from None
        except ChatLimit as exc:
            if ttl == 0 and exc.why == "down" and self._read is None:
                raise ChatLimit("disconnected") from None
            raise
        except Exception as exc:  # noqa: BLE001 - M-HUB down, tool error, bad answer: only the type is kept (no payload)
            raise ChatLimit("down", type(exc).__name__) from None
        if ttl == 0:  # manual scans never read or populate the investigation cache
            return out
        with self._lock:
            self._cache = {k: v for k, v in self._cache.items() if now - v[0] < v[1]}  # expired results are let go
            while len(self._cache) >= MAX_CACHE:
                self._cache.pop(min(self._cache, key=lambda k: self._cache[k][0]))
            self._cache[key] = (now, ttl or self.fresh, out)
        if data:
            spend.oldest = min(spend.oldest or now, now)
        return out

    @property
    def user_id(self) -> str | None:
        return self.learned_user_id or getattr(self._read, "user_id", None)

    async def uncached(self, name: str, args: dict, spend: Spend, shape: Callable[[Any], Any]) -> Any:
        return await self._call(name, args, spend, shape, ttl=0)

    def cutoff(self) -> datetime:
        return datetime.fromtimestamp(self.now(), ICT) - timedelta(days=LOOKBACK_DAYS)

    async def spaces(self, spend: Spend) -> dict[str, str]:
        return await self._call("search_conversations", {"pageSize": 500}, spend, _spaces, ttl=SPACES_TTL)

    async def search(self, word: str, spend: Spend) -> Page:
        """Every named space the account is in, LOOKBACK_DAYS back (start fixed to the day, so the key is reusable)."""
        start = (datetime.fromtimestamp(self.now(), UTC) - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT00:00:00Z")
        return await self._call("search_messages", {"searchParameters": {
            "keywords": [word], "conversationTypes": ["NAMED_SPACE"], "startTime": start}, "pageSize": PAGE}, spend, project)

    async def thread(self, thread_id: str, spend: Spend) -> Page:
        """The newest PAGE messages of a thread (`more` when it is longer)."""
        return await self._call("list_messages", {"conversationId": thread_id.split("/threads/")[0], "threadId": thread_id,
                                                  "pageSize": PAGE}, spend, project)


def chat_for(api_key: str | None) -> Callable[[str], ChatSource]:
    """Share one M-HUB chat cache across projects for this account."""
    source = ChatSource(mhub_chat(api_key))
    return lambda project: source


def mhub_chat(api_key: str | None) -> Callable[[], Awaitable[ChatReader]]:
    async def open_() -> ChatReader:
        if not api_key:
            raise ChatLimit("down", "thiếu MHUB_API_KEY")
        from nippo.sources import call, mhub_tools

        tools, _ = await mhub_tools(api_key)

        async def read(name: str, args: dict) -> Any:
            return await call(tools[name], args)
        return read
    return open_
