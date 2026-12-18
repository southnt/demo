"""Per-project settings of a project review, read from review.json at the data root (optional).

A project not declared there uses the safe defaults (customer reads the comments, Japanese) and can send like any
other: a real send still needs NIPPO_SEND=1, a key and a human press on an approved draft. Declare a project only to
change those defaults or to restrict sends with send_only. Limits are config, never something the model or the chat
can change.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

FILE = "review.json"
DEFAULT_ACTIVE = ("Open", "In Progress")
LANGS = ("ja", "vi")


@dataclass(frozen=True)
class ChatSignals:
    enabled: bool = True
    spaces: Literal["all"] | tuple[str, ...] = "all"
    lookback_hours: int = 72


def named_space(space: Any) -> bool:
    return (isinstance(space, str) and bool(re.fullmatch(r"spaces/[A-Za-z0-9_-]+", space))
            and not re.match(r"spaces/(?:dm|direct)", space, re.IGNORECASE))


def chat_settings(raw: Any) -> ChatSignals:
    if raw is None:
        return ChatSignals()
    if not isinstance(raw, dict):
        return ChatSignals(enabled=False)
    spaces = raw.get("spaces", "all")
    hours = raw.get("lookback_hours")
    hours = max(24, min(168, hours)) if type(hours) is int else 72
    enabled = raw.get("enabled", True) is True
    if spaces == "all":
        return ChatSignals(enabled, "all", hours)
    if not isinstance(spaces, list) or not 1 <= len(spaces) <= 3 or not all(map(named_space, spaces)):
        return ChatSignals(enabled=False)
    return ChatSignals(enabled, tuple(dict.fromkeys(spaces)), hours)


@dataclass(frozen=True)
class Limits:
    ticket_days: int = 7      # one reminder per ticket per 7 days
    person_per_day: int = 2   # at most 2 reminders per assignee per 24 h; 0 = no limit
    project_per_day: int = 5  # at most 5 reminders per project per 24 h; 0 = no limit

    def text(self) -> str:
        """The limits in words, for the audit line."""
        per = [f"{n}/{who}/24h" for n, who in ((self.person_per_day, "người"), (self.project_per_day, "dự án")) if n]
        return " · ".join([f"{self.ticket_days} ngày/ticket", *per] if per else [f"{self.ticket_days} ngày/ticket", "không giới hạn lượt/24h"])


@dataclass(frozen=True)
class ProjectCfg:
    key: str
    declared: bool = False
    customer_visible: bool = True        # safe default: assume the customer reads comments
    lang: str = "ja"
    send_only: tuple[str, ...] = ()      # if set, real sends only to these issue keys (a test ticket)
    note: str = ""
    active_statuses: tuple[str, ...] = DEFAULT_ACTIVE
    limits: Limits = field(default_factory=Limits)
    handoff_statuses: dict[str, str] | None = None
    chat_signals: ChatSignals = field(default_factory=ChatSignals)

    def send_lock(self, key: str = "") -> str:
        """Why a real send is refused for this project / issue ("" = allowed by config)."""
        if self.send_only and key and key not in self.send_only:
            return f"{FILE} chỉ cho gửi thật vào {', '.join(self.send_only)}"
        return ""

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["send_only"], d["active_statuses"] = list(self.send_only), list(self.active_statuses)
        if self.chat_signals.spaces != "all":
            d["chat_signals"]["spaces"] = list(self.chat_signals.spaces)
        return d


def _limits(raw: Any, base: Limits) -> Limits:
    if not isinstance(raw, dict):
        return base
    vals = {k: raw[k] for k in ("ticket_days", "person_per_day", "project_per_day")
            if isinstance(raw.get(k), int) and raw[k] >= 0}
    return Limits(**{**asdict(base), **vals})


def load(root: Path) -> dict[str, Any]:
    """The raw file, or {} if missing or unreadable (logged, never fatal: reviewing is read-only)."""
    p = root / FILE
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        logger.warning("Cannot read %s: %s", p, exc)
        return {}


def project(root: Path, key: str) -> ProjectCfg:
    data = load(root)
    limits = _limits(data.get("limits"), Limits())
    active = tuple(s for s in (data.get("active_statuses") or []) if isinstance(s, str)) or DEFAULT_ACTIVE
    raw = (data.get("projects") or {}).get(key)
    if not isinstance(raw, dict):
        return ProjectCfg(key, active_statuses=active, limits=limits)
    lang = raw.get("lang") if raw.get("lang") in LANGS else "ja"
    only = tuple(k for k in (raw.get("send_only") or []) if isinstance(k, str))
    own = tuple(s for s in (raw.get("active_statuses") or []) if isinstance(s, str))
    labels = raw.get("handoff_statuses")
    handoffs = None
    if isinstance(labels, dict):
        handoffs = {k: v.strip() for k, v in labels.items() if k.strip() and isinstance(v, str) and v.strip()}
    return ProjectCfg(key, declared=True, customer_visible=raw.get("customer_visible", True) is not False, lang=lang,
                      send_only=only, note=str(raw.get("note", ""))[:200],
                      active_statuses=own or active, handoff_statuses=handoffs,
                      limits=_limits(raw.get("limits"), limits), chat_signals=chat_settings(raw.get("chat_signals")))


def backlog_url(root: Path) -> str | None:
    """The Backlog space for ticket links: NIPPO_BACKLOG_URL in .env, else "backlog_url" in review.json, else the space
    found through M-HUB at startup. Same strict check for all (https://<space>.backlog.jp|.backlog.com|.backlogtool.com)."""
    import os

    from nippo.links import backlog_base, valid_base

    env = valid_base(os.environ.get("NIPPO_BACKLOG_URL", ""))
    return env or valid_base(str(load(root).get("backlog_url", ""))) or backlog_base()


def declared(root: Path) -> list[str]:
    """Only projects declared in review.json appear in the suggestions."""
    return [k for k, v in (load(root).get("projects") or {}).items() if isinstance(v, dict)]


def from_dict(d: dict[str, Any]) -> ProjectCfg:
    """Back from the checkpoint (State.scope)."""
    return ProjectCfg(d["key"], d.get("declared", False), d.get("customer_visible", True), d.get("lang", "ja"),
                      tuple(d.get("send_only", ())), d.get("note", ""), tuple(d.get("active_statuses", DEFAULT_ACTIVE)),
                      Limits(**d.get("limits", {})), d.get("handoff_statuses"), chat_settings(d.get("chat_signals")))
