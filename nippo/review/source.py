"""Read a whole project from Backlog (M-HUB MCP, read tools only) into a snapshot file with a hash.

`Reader` is the only door to Backlog here: an async call(tool_name, args) that refuses any tool not in READ_TOOLS.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from nippo.review.daily import project_event
from nippo.review.rules import norm_issue
from nippo.sources import ICT, call, to_ict

logger = logging.getLogger(__name__)
ACTIVITY_TIMEOUT = 6

Reader = Callable[[str, dict], Awaitable[Any]]
OpenReader = Callable[[str], Awaitable[Reader]]  # project key → reader
READ_TOOLS = frozenset({"get_project", "count_issues", "get_issues", "get_project_users", "get_issue", "get_space_activities"})
DIR_TOOLS = ("get_project_list", "get_space")  # read-only, for the project picker and ticket links
OPEN_STATUS_IDS = [1, 2, 3]  # Backlog's built-in Open, In Progress, Resolved; Closed (4) is not read
CLOSED_STATUS_ID = 4         # total − closed − built-in open = tickets in the project's custom statuses
PAGE, MAX_PAGES, TIMEOUT = 100, 30, 60


class SourceError(RuntimeError):
    """The project could not be read (unknown key, no access, M-HUB down)."""


def mhub_reader(api_key: str | None) -> OpenReader:
    """Open read-only Backlog tools for a project through M-HUB."""
    async def open_(project: str) -> Reader:
        if not api_key:
            raise SourceError("Thiếu MHUB_API_KEY trong .env: không đọc được Backlog.")
        from nippo.sources import mhub_tools

        _, bl = await mhub_tools(api_key)

        async def read(name: str, args: dict) -> Any:
            if name not in READ_TOOLS:  # the review never writes through this door
                raise PermissionError(name)
            return await asyncio.wait_for(call(bl[name], args), TIMEOUT)
        return read
    return open_


async def space_dir(api_key: str) -> tuple[list[tuple[str, str]], str | None]:
    """(project key, name) of every not-archived project this M-HUB account can see, and the Backlog space URL.
    get_space gives only the space key, so ask the hosts: the older backlogtool.com has a host name only for real spaces;
    a space on backlog.com answers on its own host there, while an unknown name is sent to the backlog.com home page;
    anything else (or no answer) means backlog.jp."""
    import httpx

    from nippo.sources import mhub_tools

    _, bl = await mhub_tools(api_key)
    rows = await asyncio.wait_for(call(bl[DIR_TOOLS[0]], {"archived": False}), TIMEOUT)
    projects = sorted({(p["projectKey"], str(p.get("name") or "")[:80]) for p in rows or []
                       if isinstance(p, dict) and isinstance(p.get("projectKey"), str) and not p.get("archived")})
    space = await asyncio.wait_for(call(bl[DIR_TOOLS[1]], {}), TIMEOUT)
    key = space.get("spaceKey") if isinstance(space, dict) else None
    if not (isinstance(key, str) and re.fullmatch(r"[a-z0-9-]{1,64}", key, re.IGNORECASE)):
        return projects, None
    key = key.lower()
    base = f"https://{key}.backlog.jp"
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        for host in (f"{key}.backlogtool.com", f"{key}.backlog.com"):
            try:
                res = await client.get(f"https://{host}/")
            except httpx.HTTPError:
                continue
            to = res.headers.get("location", "")
            if res.is_redirect and (to.startswith("/") or host in to.lower()):
                base = f"https://{host}"
                break
    return projects, base


def _count(res: Any) -> int:
    if isinstance(res, dict) and isinstance(res.get("count"), int):
        return res["count"]
    if isinstance(res, int):
        return res
    raise SourceError(f"count_issues trả về dạng lạ: {type(res).__name__}")


async def read_activities(read: Reader, project_id: int, as_of: datetime, days: int = 7,
                          *, project_key: str | None = None) -> tuple[list[dict], dict]:
    """Read the space feed under a separate total budget. Only completed pages establish coverage."""
    as_of = as_of.astimezone(ICT)
    lower = as_of - timedelta(days=days)
    events: dict[int, dict] = {}
    oldest = None
    pages = 0
    error = None
    args = {"order": "desc", "count": PAGE}
    try:
        async with asyncio.timeout(ACTIVITY_TIMEOUT):
            for _ in range(3):
                batch = await read("get_space_activities", args)
                if not isinstance(batch, list):
                    raise SourceError("Invalid activity page")
                pages += 1
                if not batch:
                    break
                cursor = min(int(row["id"]) for row in batch)  # maxId is exclusive
                if "maxId" in args and cursor >= args["maxId"]:
                    error = "stalled"
                    break
                times = [to_ict(row["created"]) for row in batch]
                for row, at in zip(batch, times, strict=True):
                    if (row.get("project") or {}).get("id") != project_id or not lower <= at <= as_of:
                        continue
                    aid = int(row["id"])
                    if aid not in events:
                        events[aid] = project_event(row, project_key)
                oldest = min(times) if oldest is None else min(oldest, *times)
                if oldest < lower:
                    break
                args = {**args, "maxId": cursor}
            else:
                error = "page_limit"
    except Exception as exc:  # noqa: BLE001 - optional feed must never block the issue review
        error = type(exc).__name__
    if error:
        logger.warning("Partial activity coverage after %d pages (%s)", pages, error)
    return list(events.values()), {"complete": error is None, "oldest": oldest.isoformat() if oldest else None,
                                   "pages": pages, "error": error}


async def read_project(read: Reader, key: str, say: Callable[[str], None] = lambda _: None,
                       clock: Callable[[], datetime] = lambda: datetime.now(ICT)) -> dict:
    """Every not-closed ticket of the project, page by page, with the counts that tell whether we got them all."""
    proj = await read("get_project", {"projectKey": key})
    if not isinstance(proj, dict) or not isinstance(proj.get("id"), int):
        raise SourceError(f"Không đọc được dự án {key} (sai mã hoặc tài khoản không có quyền).")
    pid = proj["id"]
    total_all = _count(await read("count_issues", {"projectId": [pid]}))
    want = _count(await read("count_issues", {"projectId": [pid], "statusId": OPEN_STATUS_IDS}))
    closed = _count(await read("count_issues", {"projectId": [pid], "statusId": [CLOSED_STATUS_ID]}))
    seen: dict[str, dict] = {}
    for page in range(MAX_PAGES):
        batch = await read("get_issues", {"projectId": [pid], "statusId": OPEN_STATUS_IDS, "count": PAGE,
                                          "offset": page * PAGE, "sort": "created", "order": "asc"})
        for it in batch or []:
            if isinstance(it, dict) and it.get("issueKey"):
                n = norm_issue(it)
                seen[n["key"]] = n
        say(f"Đã đọc {len(seen)}/{want} ticket chưa đóng của {key}…")
        if not batch or len(batch) < PAGE:
            break
    other = max(total_all - closed - want, 0)
    if other:  # custom statuses: no tool lists their ids, so read every status (Closed usually sorts last) and drop Closed
        need = want + other
        for page in range(MAX_PAGES):
            batch = await read("get_issues", {"projectId": [pid], "count": PAGE, "offset": page * PAGE,
                                              "sort": "status", "order": "asc"})
            for it in batch or []:
                if isinstance(it, dict) and it.get("issueKey") and (it.get("status") or {}).get("id") != CLOSED_STATUS_ID:
                    n = norm_issue(it)
                    seen[n["key"]] = n
            say(f"Đã đọc {len(seen)}/{need} ticket chưa đóng của {key} (gồm trạng thái tùy chỉnh)…")
            if len(seen) >= need or not batch or len(batch) < PAGE:
                break
        want = need
    users = await read("get_project_users", {"projectKey": key})
    members = [{"id": u["id"], "name": str(u.get("name", ""))} for u in users or []
               if isinstance(u, dict) and isinstance(u.get("id"), int)]
    issues = sorted(seen.values(), key=lambda i: int(i["key"].rsplit("-", 1)[1]))
    as_of = clock().astimezone(ICT).replace(microsecond=0)
    activity, coverage = await read_activities(read, pid, as_of, project_key=key)
    return {"project": key, "project_id": pid, "fetched_at": as_of.isoformat(),
            "activity": activity, "activity_coverage": coverage,
            "total_all": total_all, "total_open": want, "other_status": other,
            "issues": issues, "members": members,
            "statuses": sorted({i["status"] for i in issues}), "types": sorted({i["type"] for i in issues})}


def save_snapshot(root: Path, run_id: str, snap: dict) -> tuple[str, str]:
    """data/review/<run>/snapshot.json written whole (tmp + replace); returns (path, sha256)."""
    folder = root / "data" / "review" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(snap, ensure_ascii=False, sort_keys=True, indent=1).encode()
    path, tmp = folder / "snapshot.json", folder / ".snapshot.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, path)
    return str(path), hashlib.sha256(raw).hexdigest()


def load_snapshot(path: str, sha: str) -> dict:
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha:
        raise SourceError(f"Snapshot {path} đã bị sửa sau khi đọc (hash khác): chạy review lại.")
    return json.loads(raw)
