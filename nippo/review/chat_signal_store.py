"""One atomic, checksum-verified observation per project, outside graph state."""
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from nippo.review.chat_signals import VERSION, ChatSignal, Result, thread_link
from nippo.review.config import ProjectCfg


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def path(root: Path, cfg: ProjectCfg) -> Path:
    return root / "data" / "chat_signals" / f"{cfg.key}.json"


def save(root: Path, cfg: ProjectCfg, result: Result) -> None:
    data = {"project": cfg.key, "version": VERSION, "settings": _digest(asdict(cfg.chat_signals)), "result": asdict(result)}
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
    r = data["result"]
    signals = tuple(ChatSignal(**s) for s in r["signals"])
    for s in signals:
        if s.project != cfg.key or s.link != thread_link(s.thread_id, cfg.chat_signals.spaces):
            raise ValueError("Invalid Chat reference")
    return Result(r["scanned_at"], r["coverage"], tuple(r["reasons"]), signals)
