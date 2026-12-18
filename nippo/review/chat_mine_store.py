"""One atomic account snapshot. Dismissals survive scan and matcher changes."""
import hashlib
import json
import os
import threading
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

from nippo.review.chat_mine import VERSION, Item, Result, thread_id
from nippo.review.chat_read import thread_link
from nippo.review.config import ChatMine
from nippo.sources import ICT

_LOCK = threading.RLock()


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def path(root: Path) -> Path:
    return root / "data" / "chat_mine" / "mine.json"


def _account():
    # chat_for uses one M-HUB key per site. Key rotation invalidates local observations.
    return hashlib.sha256(("chat-mine-v1:" + os.getenv("MHUB_API_KEY", "")).encode()).hexdigest()


def _write(root, data):
    target = path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sha256": _digest(data), "data": data}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def _read(root):
    try:
        record = json.loads(path(root).read_bytes())
    except FileNotFoundError:
        return {}
    data = record["data"]
    if _digest(data) != record["sha256"]:
        raise ValueError("Invalid personal Chat scan")
    if data["account"] != _account():
        return {}
    now = datetime.now(ICT)
    kept = {mid: at for mid, at in data["dismissed"].items()
            if now - timedelta(days=30) < datetime.fromisoformat(at) <= now}
    if kept != data["dismissed"]:
        data["dismissed"] = kept
        _write(root, data)
    return data


def save(root: Path, settings: ChatMine, result: Result) -> Result:
    with _LOCK:
        try:
            dismissed = _read(root).get("dismissed", {})
        except (ValueError, KeyError, TypeError, AttributeError):
            dismissed = {}  # A new scan can repair a corrupt file.
        visible = replace(result, items=tuple(i for i in result.items if i.message_id not in dismissed))
        _write(root, {"version": VERSION, "account": _account(), "settings": asdict(settings),
                      "result": asdict(visible), "dismissed": dismissed})
        return visible


def load(root: Path, settings: ChatMine) -> Result | None:
    if not settings.enabled:
        return None
    with _LOCK:
        data = _read(root)
    if not data or data["version"] != VERSION or data["settings"] != asdict(settings):
        return None
    r = data["result"]
    items = tuple(Item(**i) for i in r["items"])
    for i in items:
        if i.link != thread_link(thread_id(i.message_id), "all"):
            raise ValueError("Invalid personal Chat link")
    return Result(r["scanned_at"], r["coverage"], tuple(r["reasons"]), items)


def dismiss(root: Path, settings: ChatMine, mid: str) -> bool:
    with _LOCK:
        result = load(root, settings)
        if not result or not any(i.message_id == mid for i in result.items):
            return False
        data = _read(root)
        data["dismissed"][mid] = datetime.now(ICT).isoformat()
        data["result"]["items"] = [i for i in data["result"]["items"] if i["message_id"] != mid]
        _write(root, data)
        return True
