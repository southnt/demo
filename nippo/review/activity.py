"""Per-node instrumentation. Never checkpoint prompts, tool arguments, raw responses or message bodies here."""
from __future__ import annotations

from contextvars import ContextVar
from math import isfinite
from time import perf_counter
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage

_current: ContextVar[dict | None] = ContextVar("review_activity", default=None)


def measured(fn: Any) -> Any:
    # LangGraph injects runtime by name. Keep interrupt() inside the original node,
    # so waiting for a human is never included in the duration.
    from inspect import signature

    needs_context = "runtime" in signature(fn).parameters

    def run(state, runtime):
        event = {"node": fn.__name__}
        token = _current.set(event)
        start = perf_counter()
        try:
            update = fn(state, runtime) if needs_context else fn(state)
            event["ms"] = round((perf_counter() - start) * 1000, 1)
            return {**update, "execution": event}
        finally:
            _current.reset(token)

    return run


def record(**fields: Any) -> None:
    event = _current.get()
    if event is not None:
        event.update(fields)


def completed(messages: list, names: set[str]) -> None:
    turns = [m for m in messages if isinstance(m, AIMessage)]
    results = [m for m in messages if isinstance(m, ToolMessage) and m.name in names]
    record(turns=len(turns), tools=[{"name": m.name, "status": m.status} for m in results], structured=True)
    totals = [(m.usage_metadata or {}).get("total_tokens") for m in turns]
    if totals and all(isinstance(n, int) and n >= 0 for n in totals):
        record(tokens=sum(totals))
    costs = [m.response_metadata.get("cli_cost_usd") for m in turns]
    if costs and all(isinstance(n, (float, int)) and isfinite(n) and n >= 0 for n in costs):
        record(cost_usd=sum(costs))
    if turns and isinstance(model := turns[-1].response_metadata.get("model_name"), str):
        record(model=model[:80])
