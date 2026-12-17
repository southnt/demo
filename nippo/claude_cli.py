"""A LangChain chat model backed by the `claude` CLI (`claude -p`), for NIPPO_PROVIDER=claude-cli.

Each model turn is one `claude -p` call: the conversation so far is sent as text, the tools are described in the
prompt, and `--json-schema` makes the CLI return {text, tool_calls}. LangChain's create_agent then runs the tools
exactly as with an API model. The CLI uses the user's own `claude` login; this code never reads its credentials.

The CLI runs with no built-in tools, no MCP servers and no settings files, in an empty temporary folder, so it can
only answer: it cannot read files, run commands or call M-HUB. API keys are removed from its environment so it
cannot silently bill an API key instead of the login.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

TIMEOUT = 600  # seconds for one model turn
HIDDEN_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "DEEPSEEK_API_KEY", "MHUB_API_KEY")
TURN = """Reply with your next assistant turn as the structured output:
- "tool_calls": the tools to call now. Several independent calls may go in one turn. Copy argument names exactly.
- "text": a short note for the log (may be empty).
Follow the system prompt's steps in order: use the lookup tools it asks for before the tool that returns the final
result, and call that final tool only once, when everything is gathered.
{must}"""


class ClaudeCLIError(RuntimeError):
    """The claude CLI failed, timed out or returned no usable answer."""


Runner = Callable[[list[str], str, dict[str, str], str], subprocess.CompletedProcess]


def _run(argv: list[str], stdin: str, env: dict[str, str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, env=env, cwd=cwd, timeout=TIMEOUT,
                          check=False)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content or [])


def transcript(messages: Sequence[BaseMessage]) -> tuple[str, str]:
    """(system prompt, conversation as text) for one CLI call."""
    system, parts = [], []
    for m in messages:
        if isinstance(m, SystemMessage):
            system.append(_text(m.content))
        elif isinstance(m, HumanMessage):
            parts.append(f"## User\n{_text(m.content)}")
        elif isinstance(m, AIMessage):
            calls = [{"id": c["id"], "name": c["name"], "args": c["args"]} for c in m.tool_calls]
            parts.append(f"## Assistant\n{_text(m.content)}"
                         + (f"\nTool calls: {json.dumps(calls, ensure_ascii=False)}" if calls else ""))
        elif isinstance(m, ToolMessage):
            parts.append(f"## Tool result for {m.tool_call_id} ({m.name or 'tool'})\n{_text(m.content)}")
    return "\n\n".join(system), "\n\n".join(parts)


class ChatClaudeCLI(BaseChatModel):
    """`claude -p` as a tool-calling chat model."""

    model: str = ""  # --model (e.g. sonnet, opus); empty = the CLI's default
    effort: str = "medium"
    binary: str = "claude"
    tools_spec: list[dict] = Field(default_factory=list)
    tool_choice: Any = None
    runner: Runner | None = Field(default=None, exclude=True)

    @property
    def _llm_type(self) -> str:
        return "claude-cli"

    def bind_tools(self, tools: Sequence[Any], *, tool_choice: Any = None, **kwargs: Any) -> "ChatClaudeCLI":
        specs = [convert_to_openai_tool(t)["function"] for t in tools]
        return self.model_copy(update={"tools_spec": specs, "tool_choice": tool_choice})

    def _schema(self) -> dict:
        forced = self.tool_choice if isinstance(self.tool_choice, str) and self.tool_choice not in (
            "auto", "any", "required", "none") else None
        specs = [s for s in self.tools_spec if forced is None or s["name"] == forced]
        call = {"anyOf": [{"type": "object", "properties": {"name": {"type": "string", "enum": [s["name"]]},
                                                             "args": s.get("parameters") or {"type": "object"}},
                           "required": ["name", "args"]} for s in specs]}
        calls: dict = {"type": "array", "items": call}
        if self.tool_choice in ("any", "required") or forced:
            calls["minItems"] = 1
        return {"type": "object", "properties": {"text": {"type": "string"}, "tool_calls": calls},
                "required": ["text", "tool_calls"]}

    def _argv(self, system: str) -> list[str]:
        argv = [self.binary, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--no-session-persistence", "--effort", self.effort,
                "--system-prompt", system or "You are a helpful assistant."]
        if self.model:
            argv += ["--model", self.model]
        if self.tools_spec:
            argv += ["--json-schema", json.dumps(self._schema(), ensure_ascii=False)]
        return argv

    def _prompt(self, conversation: str) -> str:
        if not self.tools_spec:
            return conversation
        tools = "\n".join(f'- {s["name"]}: {s.get("description", "")}\n  args schema: '
                          f'{json.dumps(s.get("parameters", {}), ensure_ascii=False)}' for s in self.tools_spec)
        must = "You must call at least one tool." if self.tool_choice in ("any", "required") else ""
        return f"# Tools\n{tools}\n\n# Conversation\n{conversation}\n\n# Your turn\n{TURN.format(must=must)}"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None,
                  **kwargs: Any) -> ChatResult:
        system, conversation = transcript(messages)
        env = {k: v for k, v in os.environ.items() if k not in HIDDEN_ENV}
        run = self.runner or _run
        with tempfile.TemporaryDirectory(prefix="nippo-cli-") as cwd:
            try:
                done = run(self._argv(system), self._prompt(conversation), env, cwd)
            except subprocess.TimeoutExpired as exc:
                raise ClaudeCLIError(f"claude CLI không trả lời sau {TIMEOUT} giây") from exc
            except OSError as exc:
                raise ClaudeCLIError(f"Không chạy được lệnh claude ({exc})") from exc
        try:
            out = json.loads(done.stdout)
        except ValueError:
            out = None
        if done.returncode != 0 or not isinstance(out, dict) or out.get("is_error"):
            why = (out or {}).get("result") if isinstance(out, dict) else (done.stderr or done.stdout)
            raise ClaudeCLIError(f"claude CLI báo lỗi (mã {done.returncode}): {str(why or '').strip()[:300]}")
        return ChatResult(generations=[ChatGeneration(message=self._message(out))])

    def _message(self, out: dict) -> AIMessage:
        usage = out.get("usage") or {}
        tokens_in = sum(int(usage.get(k) or 0) for k in (
            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        tokens_out = int(usage.get("output_tokens") or 0)
        meta = {"model_name": ",".join(out.get("modelUsage") or {}) or self.model or "claude-cli",
                "cli_cost_usd": out.get("total_cost_usd")}
        meta_usage = {"input_tokens": tokens_in, "output_tokens": tokens_out, "total_tokens": tokens_in + tokens_out}
        if not self.tools_spec:
            return AIMessage(content=str(out.get("result") or ""), response_metadata=meta, usage_metadata=meta_usage)
        data = out.get("structured_output")
        if not isinstance(data, dict):
            raise ClaudeCLIError("claude CLI không trả kết quả theo khuôn JSON")
        names = {s["name"] for s in self.tools_spec}
        calls = []
        for c in data.get("tool_calls") or []:
            if not isinstance(c, dict) or c.get("name") not in names or not isinstance(c.get("args"), dict):
                raise ClaudeCLIError(f"claude CLI gọi tool không hợp lệ: {str(c)[:200]}")
            calls.append({"name": c["name"], "args": c["args"], "id": f"call_{uuid.uuid4().hex[:12]}",
                          "type": "tool_call"})
        return AIMessage(content=str(data.get("text") or ""), tool_calls=calls, response_metadata=meta,
                         usage_metadata=meta_usage)


def find_binary() -> str | None:
    return shutil.which(os.getenv("NIPPO_CLAUDE_BIN", "claude"))
