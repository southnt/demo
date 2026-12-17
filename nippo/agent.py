"""The read-only report agent (create_agent + tools). nippo/graph.py runs it as one node of the graph."""

from __future__ import annotations

import json
import os
from typing import Any

from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy, ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import tool
from langgraph.config import get_stream_writer

from nippo.report import DailyReport
from nippo.sources import DayCache

SYSTEM = """You write the daily report (日報) of {me} for {day} (ICT, UTC+7).
Today's plan:
{plan}

For EVERY plan task:
1. If the id is a Backlog key (e.g. PRJ-123), call get_backlog_issue first.
2. Call search_chat with the task id, its hints and 1-3 distinctive title words. Search again with other words if nothing relevant comes back.
3. Decide the status from evidence dated {day} or the day before:
   - "Done": a record shows the work finished (e.g. Backlog status Resolved, or an explicit "xong / done / merged").
   - "Đang làm": a record shows work or discussion on it.
   - "Chưa đủ bằng chứng": nothing relevant found. Never guess.
4. evidence: copy quotes VERBATIM from ONE field of a record the tool returned for THIS task (max 200 chars), with the exact id.
   Chat: part of "text". Backlog issue (id = the key): the value only, e.g. Resolved, not "status": "Resolved". Comment: id KEY#cN.
   Python checks every quote and drops fakes; a dropped quote also cancels the blocker.
5. blocker: name the person and what {me} is waiting for, only if a record shows it; else "".
6. next_action: ONE concrete step for tomorrow that follows from the evidence (what, with whom). Never just "continue".
Ignore personal or social chat (exams, films, jokes); never put it in the report.
summary_ja and next_action_ja: polite business Japanese (です・ます, 敬語). Vietnamese fields: short and concrete."""


DEEPSEEK_URL = "https://api.deepseek.com/anthropic"  # DeepSeek's Anthropic-format endpoint


class ModelConfigError(ValueError):
    """.env does not say which model to use or lacks its key."""


class AgentStopped(RuntimeError):
    """The agent ran out of model turns or ended without the structured result: nothing is saved."""


MAX_TURNS = 40  # model turns per agent run; a real run needs ~5-15. Caps the cost of a model stuck in a loop.
LIMITS = {"recursion_limit": 2 * MAX_TURNS + 1}  # create_agent: one model step + one tools step per turn


PROVIDERS = ("anthropic", "deepseek", "claude-cli")


def provider() -> str:
    """NIPPO_PROVIDER: "anthropic" (default, Claude API), "deepseek", or "claude-cli" (the local `claude -p` login)."""
    name = os.getenv("NIPPO_PROVIDER", "anthropic").strip().lower() or "anthropic"
    if name not in PROVIDERS:
        raise ModelConfigError(f'NIPPO_PROVIDER="{name}" không hợp lệ: dùng anthropic, deepseek hoặc claude-cli.')
    return name


def configured_model() -> str:
    """Model requested from the configured provider. An empty CLI option uses its own default."""
    key, default = {
        "anthropic": ("NIPPO_MODEL", "claude-opus-5-5"),
        "deepseek": ("DEEPSEEK_MODEL", "deepseek-v4-pro"),
        "claude-cli": ("NIPPO_CLI_MODEL", ""),
    }[provider()]
    return os.getenv(key, default)


def provider_label() -> str:
    """Who receives the data on a real run, for the CLI and the web page."""
    name = os.getenv("NIPPO_PROVIDER", "").strip().lower()
    return {"deepseek": "DeepSeek", "claude-cli": "Anthropic qua claude CLI (tài khoản Claude của bạn)"}.get(
        name, "Anthropic")


FINISH_WITH = "\nWhen you are done, call the {tool} tool exactly once with the full result. Never answer in plain text."


def make_model() -> BaseChatModel:
    from langchain_anthropic import ChatAnthropic

    if provider() == "claude-cli":
        from nippo.claude_cli import ChatClaudeCLI, find_binary

        binary = find_binary()
        if not binary:
            raise ModelConfigError("Không tìm thấy lệnh claude (đang đặt NIPPO_PROVIDER=claude-cli). "
                                   "Cài Claude Code và đăng nhập bằng lệnh claude, hoặc đặt NIPPO_CLAUDE_BIN.")
        return ChatClaudeCLI(binary=binary, model=configured_model(),
                             effort=os.getenv("NIPPO_EFFORT", "medium"))
    if provider() == "deepseek":
        key = os.getenv("DEEPSEEK_API_KEY")
        if not key:
            raise ModelConfigError("Thiếu DEEPSEEK_API_KEY trong .env (đang đặt NIPPO_PROVIDER=deepseek).")
        # Same LangChain class: DeepSeek accepts the Anthropic Messages format at its own URL.
        return _deepseek_class()(
            model=configured_model(),
            base_url=DEEPSEEK_URL,
            api_key=key,
            max_tokens=16000,
            streaming=True,
            thinking={"type": "adaptive"},  # DeepSeek: same as enabled. Without thinking it looped on one search
            reasoning_effort=os.getenv("NIPPO_EFFORT", "medium"),  # DeepSeek maps medium to high
        )
    return ChatAnthropic(
        model=configured_model(),
        max_tokens=16000,
        streaming=True,  # long reasoning turns: avoid HTTP timeouts
        reasoning_effort=os.getenv("NIPPO_EFFORT", "medium"),
        betas=["server-side-fallback-2026-07-01"],
        model_kwargs={"fallbacks": "default"},
    )


def _deepseek_class() -> type:
    from langchain_anthropic import ChatAnthropic

    class ChatDeepSeekAnthropic(ChatAnthropic):
        """ToolStrategy binds tools with tool_choice="any"; DeepSeek refuses a forced tool call while thinking.
        Leave the choice to the model: the prompt tells it to finish by calling the output tool, and gather
        stops with AgentStopped if it answers in plain text instead."""

        def bind_tools(self, tools: Any, *, tool_choice: Any = None, **kwargs: Any) -> Any:
            return super().bind_tools(tools, tool_choice=None if tool_choice == "any" else tool_choice, **kwargs)

    return ChatDeepSeekAnthropic


def output_format(model: BaseChatModel, schema: type) -> ProviderStrategy | ToolStrategy:
    """Claude API: native structured output. DeepSeek's endpoint ignores output_config.format, and the claude CLI
    has no tool calls of its own, so there the schema becomes a tool the agent must call last (ToolStrategy);
    the result is the same pydantic object."""
    url = str(getattr(model, "anthropic_api_url", "") or "")
    if url.startswith(DEEPSEEK_URL) or getattr(model, "_llm_type", "") == "claude-cli":
        return ToolStrategy(schema)
    return ProviderStrategy(schema)


def _emit(event: dict) -> None:
    try:
        get_stream_writer()(event)
    except (RuntimeError, KeyError):  # tool called outside a graph run (unit tests, direct invoke)
        pass


def make_tools(cache: DayCache, seen: dict[str, set[str]]) -> list:
    """`seen` records which record ids each task's tool calls returned; verify() only accepts those."""

    tried: set[tuple[str, str]] = set()

    @tool
    def search_chat(task_id: str, query: str) -> str:
        """Search Google Chat messages (yesterday + today) by keywords. Returns whole threads around hits."""
        key = (task_id, " ".join(query.lower().split()))
        if key in tried:  # a model stuck in a loop repeats one search; tell it to move on
            _emit({"tool": "search_chat", "task": task_id, "query": query, "hits": 0})
            return (f'Already searched "{query}" for {task_id}. Use other words, or stop: if nothing relevant was '
                    'found, the status is "Chưa đủ bằng chứng".')
        tried.add(key)
        hits = cache.search_chat(query)
        seen.setdefault(task_id, set()).update(m["id"] for m in hits)
        _emit({"tool": "search_chat", "task": task_id, "query": query, "hits": len(hits)})
        shown = [{k: v for k, v in m.items() if k != "sender_email"} for m in hits]  # emails never go to the model
        return json.dumps(shown, ensure_ascii=False) if hits else "No messages found."

    @tool
    def get_backlog_issue(task_id: str) -> str:
        """Get a Backlog issue's status, due date and comments from yesterday/today."""
        issue = cache.issues.get(task_id)
        if issue:
            seen.setdefault(task_id, set()).add(task_id)
        _emit({"tool": "get_backlog_issue", "task": task_id, "found": issue is not None})
        return json.dumps(issue, ensure_ascii=False) if issue else f"{task_id} is not in today's Backlog data."

    return [search_chat, get_backlog_issue]


def build_report_agent(model: BaseChatModel, cache: DayCache, plan: dict) -> tuple[Any, dict[str, set[str]]]:
    lines = [f'- {t["id"]}: {t["title"]} (hints: {", ".join(t.get("hints", [])) or "-"})' for t in plan["tasks"]]
    prompt = SYSTEM.format(me=cache.me["name"], day=cache.day.isoformat(), plan="\n".join(lines))
    seen: dict[str, set[str]] = {}
    fmt = output_format(model, DailyReport)
    if isinstance(fmt, ToolStrategy):
        prompt += FINISH_WITH.format(tool=DailyReport.__name__)
    agent = create_agent(model, make_tools(cache, seen), system_prompt=prompt, response_format=fmt)
    return agent, seen
