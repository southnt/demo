"""Read-only Chat access shared by the personal scan: whitelisted tools, thread links and page validation."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from nippo.links import chat_url
from nippo.review.chat import ChatLimit
from nippo.review.config import named_space

TOOLS = frozenset({"list_messages", "search_messages"})
DEADLINE = 20  # one scan: up to 5 calls of ~2 s each (measured live, 2026-12-18)
MENTION = re.compile(r'<chat-user\b[^>]*?\sdata-user="(users/[A-Za-z0-9_-]+)"[^>]*>.*?</chat-user>', re.DOTALL)


def thread_link(thread_id: str, spaces: tuple[str, ...] | str) -> str:
    space, _, suffix = thread_id.partition("/threads/")
    url = chat_url(f"{space}/messages/{suffix}.{suffix}")
    if not named_space(space) or (spaces != "all" and space not in spaces) or not url:
        raise ValueError("Invalid Chat thread")
    return url + "?cls=10"


def utc(at: datetime) -> str:
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Projection:
    start: datetime
    end: datetime
    base: str | None
    reasons: set[str] = field(default_factory=set)

    def page(self, data, project):
        if isinstance(data, dict) and (data.get("code") == 429 or data.get("status") == "RESOURCE_EXHAUSTED"):
            raise ChatLimit("rate")
        if isinstance(data, dict) and not data.keys() & {"messages", "error", "code", "status"}:
            data = {**data, "messages": []}  # an empty last page comes back as {} (checked live, 2026-12-18)
        if (not isinstance(data, dict) or "error" in data or not isinstance(data.get("messages"), list)
                or data.get("conversationType", "NAMED_SPACE") != "NAMED_SPACE"):
            raise ChatLimit("down")
        token = data.get("nextPageToken") or ""
        if not isinstance(token, str):
            raise ChatLimit("down")
        for m in data["messages"]:
            try:
                project(m)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                self.reasons.add("malformed")
        return token


async def read(source, name, args, spend, shape):
    if name not in TOOLS:
        raise PermissionError(name)
    return await source.uncached(name, args, spend, shape)
