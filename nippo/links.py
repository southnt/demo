"""Links from the web page back to the source records: a Google Chat message, a Backlog issue or comment.

Page only: the report .md files keep plain ids (the ja report goes to customers, who cannot open our chat).
URLs are built from strict id patterns, never from free text, so a quote cannot inject a link.

- Chat: `spaces/{space}/messages/{thread}.{message}` → https://chat.google.com/room/{space}/{thread}/{message}
  (the web "Copy link" format; Google does not document it, so a link may need checking once).
- Backlog: NIPPO_BACKLOG_URL (e.g. https://yourspace.backlog.jp, or the older .backlogtool.com) in .env; without it, the space
  `nippo web` found through M-HUB at startup (remember_base); with neither, ids stay plain text.
  `KEY-123` → {base}/view/KEY-123, `KEY-123#c45` → {base}/view/KEY-123#comment-45.
"""

from __future__ import annotations

import html
import os
import re

_CHAT = re.compile(r"spaces/([A-Za-z0-9_-]+)/messages/([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)")
_ISSUE = re.compile(r"([A-Z][A-Z0-9_]+-\d+)(?:#c(\d+))?")
_BASE = re.compile(r"https://[a-z0-9-]+\.(?:backlog\.(?:jp|com)|backlogtool\.com)")


def chat_url(msg_id: str) -> str | None:
    m = _CHAT.fullmatch(msg_id)
    return f"https://chat.google.com/room/{m[1]}/{m[2]}/{m[3]}" if m else None


def valid_base(url: str) -> str | None:
    """`url` if it is exactly https://<space>.backlog.jp|.backlog.com|.backlogtool.com (no path, no other host)."""
    base = url.strip().rstrip("/")
    return base if _BASE.fullmatch(base) else None


_found: list[str] = []  # the space found through M-HUB (remember_base), at most one


def remember_base(url: str | None) -> None:
    """Keep the space found through M-HUB, if valid_base() accepts it; NIPPO_BACKLOG_URL still wins."""
    if base := valid_base(url or ""):
        _found[:] = [base]


def backlog_base() -> str | None:
    """NIPPO_BACKLOG_URL if valid_base() accepts it, else the space remember_base() kept."""
    return valid_base(os.environ.get("NIPPO_BACKLOG_URL", "")) or (_found[0] if _found else None)


def issue_url(ref: str, base: str | None) -> str | None:
    m = _ISSUE.fullmatch(ref)
    if not (m and base):
        return None
    return f"{base}/view/{m[1]}" + (f"#comment-{m[2]}" if m[2] else "")


def link_map(rows: list[dict]) -> dict[str, str]:
    """Shown id → URL for the day's verified rows: task ids ("KEY-1") and citations ("chat:T.M", "backlog:KEY-1#c2")."""
    base, out = backlog_base(), {}
    for r in rows:
        if url := issue_url(r["task"]["id"], base):
            out[r["task"]["id"]] = url
        for e in r.get("evidence", []):
            url = chat_url(e["id"]) if e["source"] == "chat" else issue_url(e["id"], base)
            if url:
                out[f'{e["source"]}:{e["id"].rsplit("/", 1)[-1]}'] = url
    return out


def anchor(inner_html: str, url: str) -> str:
    """`inner_html` must already be escaped; opens in a new tab and sends no referrer."""
    return f'<a class="src" href="{html.escape(url)}" target="_blank" rel="noopener noreferrer">{inner_html}</a>'
