"""Everything a day's run needs before the graph starts: fresh data, a plan, a model.

Shared by the CLI (`fetch`, `init-plan`) and the web page's start button, so both do the same steps.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from nippo.sources import DayCache


class DayNotReady(RuntimeError):
    """The day has no data and none can be fetched."""


def data_ready(root: Path, day: date) -> bool:
    folder = root / "data" / day.isoformat()
    return (folder / "backlog.json").exists() and (folder / "chat.json").exists()


def plan_path(root: Path, day: date) -> Path:
    return root / "plans" / f"{day.isoformat()}.json"


def fetch(root: Path, day: date, key: str) -> Path:
    """Pull the day from M-HUB (read-only tools) into data/<day>/; planned task ids are fetched even if quiet."""
    from nippo.sources import fetch_day

    path = plan_path(root, day)
    planned = [t["id"] for t in json.loads(path.read_text(encoding="utf-8"))["tasks"]] if path.exists() else []
    return asyncio.run(fetch_day(root, day, key, planned))


def init_plan(root: Path, day: date) -> tuple[Path, int]:
    """Bootstrap a plan from the day's open Backlog issues; people add hints / contacts / manual tasks by hand."""
    cache = DayCache.load(root, day)
    tasks = [{"id": i["key"], "title": i["summary"], "carried_days": 0, "due": i["due"], "hints": []}
             for i in cache.issues.values() if i["status"] not in ("Resolved", "Closed")]
    path = plan_path(root, day)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"date": day.isoformat(), "owner": cache.me["name"], "tasks": tasks},
                               ensure_ascii=False, indent=2), encoding="utf-8")
    return path, len(tasks)


def prepare(root: Path, day: date, say: Callable[[str], None]) -> Any:
    """Fetch (when an M-HUB key is set), write a plan if there is none, build the model; return the run's Deps."""
    from nippo.agent import make_model
    from nippo.graph import make_deps

    key = os.getenv("MHUB_API_KEY")
    if key:
        say("Đang lấy chat và Backlog mới từ M-HUB…")
        fetch(root, day, key)
    elif not data_ready(root, day):
        raise DayNotReady(f"Chưa có dữ liệu ngày {day} và .env chưa có MHUB_API_KEY để lấy (xem README, mục 1).")
    if not plan_path(root, day).exists():
        path, n = init_plan(root, day)
        say(f"Đã tạo kế hoạch {path.name} với {n} việc từ các issue Backlog đang mở.")
    model = make_model()  # ModelConfigError: missing key or bad NIPPO_PROVIDER
    plan = json.loads(plan_path(root, day).read_text(encoding="utf-8"))
    return make_deps(model, DayCache.load(root, day), plan, root)
