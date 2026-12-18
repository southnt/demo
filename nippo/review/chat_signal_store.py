"""One atomic, checksum-verified observation per project, outside graph state."""
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from nippo.review.chat_signals import (
    MAX_SPACES,
    VERSION,
    ChatSignal,
    Result,
    thread_link,
)
from nippo.review.config import ProjectCfg, named_space


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def path(root: Path, cfg: ProjectCfg) -> Path:
    return root / "data" / "chat_signals" / f"{cfg.key}.json"


def save(root: Path, cfg: ProjectCfg, result: Result) -> None:
    data = {"project": cfg.key, "version": VERSION, "spaces": cfg.chat_signals.spaces,
            "settings": _digest(asdict(cfg.chat_signals)), "result": asdict(result)}
    target = path(root, cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sha256": _digest(data), "data": data}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def load(root: Path, cfg: ProjectCfg) -> Result | None:
    if not cfg.chat_signals.enabled:
        return None
    try:
        record = json.loads(path(root, cfg).read_bytes())
    except FileNotFoundError:
        return None
    data = record["data"]
    if _digest(data) != record["sha256"] or data["project"] != cfg.key:
        raise ValueError("Invalid Chat scan")
    if data["settings"] != _digest(asdict(cfg.chat_signals)) or data["version"] != VERSION:
        return None
    if data.get("spaces") != cfg.as_dict()["chat_signals"]["spaces"]:
        return None
    r = data["result"]
    spaces = cfg.chat_signals.spaces
    discovered, count = (), 0
    if spaces == "all":
        if "discovered_spaces" not in r:
            return None  # Older key-only scans have no validated space set.
        ids = r["discovered_spaces"]
        count = r.get("scanned_count")
        if (not isinstance(ids, list) or len(ids) > MAX_SPACES or not all(map(named_space, ids))
                or len(set(ids)) != len(ids) or type(count) is not int or not 0 <= count <= len(ids)):
            raise ValueError("Invalid Chat discovery")
        discovered = tuple(ids)
        spaces = discovered[:count]
    signals = tuple(ChatSignal(**s) for s in r["signals"])
    for s in signals:
        if (s.project != cfg.key or s.space_id != s.thread_id.partition("/threads/")[0]
                or not s.message_id.startswith(s.space_id + "/messages/")
                or s.link != thread_link(s.thread_id, spaces)):
            raise ValueError("Invalid Chat reference")
    return Result(r["scanned_at"], r["coverage"], tuple(r["reasons"]), signals, discovered, count)
