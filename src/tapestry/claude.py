"""Asking Claude one question and getting an answer in a given shape.

Two ways to reach it, which differ in nothing a caller can see: `claude -p`, on the Claude Code login
the user already has, and the Claude API, with a key of this machine's own. Neither gives Claude a
tool or keeps anything of the exchange. Each has `model`, which is who answers, by the name of the
model that did once one has, and `last`, what the latest answer took.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from typing import Callable, Protocol


class Retryable(RuntimeError):
    """Transient: safe to ask the same thing again later."""


class Claude(Protocol):
    model: str
    last: dict

    def ask(self, system: str, message: str, schema: dict) -> dict:
        """Claude's answer to `message`, as `schema` describes it. Raises when it gave none."""


class ClaudeCode:
    """Run with every customization off (--safe-mode: no hooks, plugins, MCP servers or CLAUDE.md), so
    the session that answers can't trigger Tapestry's own hooks or read anything but what it's given.
    Nothing is sent that Claude Code wouldn't send anyway."""

    def __init__(self, model: str = "haiku", *, effort: str | None = "medium", timeout: float = 300.0,
                 run: Callable[[list[str], str], str] | None = None) -> None:
        self.alias, self.effort, self._timeout = model, effort, timeout
        self.model = f"claude:{model}"
        self._run = run or self._subprocess
        self.last: dict = {}

    def _subprocess(self, argv: list[str], message: str) -> str:
        try:
            done = subprocess.run(argv, input=message, capture_output=True, text=True, timeout=self._timeout,
                                  cwd=tempfile.gettempdir())
        except (subprocess.TimeoutExpired, OSError) as e:
            raise Retryable(f"claude unavailable: {type(e).__name__}") from None
        if done.returncode != 0:
            raise RuntimeError(f"claude exited {done.returncode}: {done.stderr.strip()[:200]}")
        return done.stdout

    def ask(self, system: str, message: str, schema: dict) -> dict:
        argv = ["claude", "-p", "--safe-mode", "--model", self.alias, "--tools", "", "--no-session-persistence",
                "--output-format", "json", "--system-prompt", system, "--json-schema", json.dumps(schema)]
        if self.effort:
            argv += ["--effort", self.effort]
        t0 = time.monotonic()
        out = json.loads(self._run(argv, message))
        if out.get("is_error"):
            raise RuntimeError(f"claude reported an error: {str(out.get('result'))[:200]}")
        # Claude Code can make a small call of its own to Haiku beside ours: ours is the one that cost most.
        used = out.get("modelUsage") or {}
        self.model = f"claude:{max(used, key=lambda m: used[m].get('costUSD') or 0)}" if used else self.model
        self.last = {"cost_usd": out.get("total_cost_usd"), "wall_s": time.monotonic() - t0,
                     "api_s": (out.get("duration_api_ms") or 0) / 1000, "model": self.model,
                     "output_tokens": (out.get("usage") or {}).get("output_tokens")}
        return _answered(out.get("structured_output"))


# Claude Haiku 5.5, per million tokens, for prompts up to 100K tokens (a window is at most 48K characters).
HAIKU_API_MODEL, HAIKU_USD_IN, HAIKU_USD_OUT = "claude-haiku-5-5", 0.10, 0.50


class ClaudeApi:
    """For a machine with no Claude Code login (PLAN.md stage 6)."""

    def __init__(self, model: str = HAIKU_API_MODEL, *, effort: str | None = "medium", client=None) -> None:
        self.alias, self.effort = model, effort
        self.model = f"claude-api:{model}"
        self._client = client
        self.last: dict = {}

    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def ask(self, system: str, message: str, schema: dict) -> dict:
        t0 = time.monotonic()
        response = self.client().messages.create(
            model=self.alias, max_tokens=16000, system=system, messages=[{"role": "user", "content": message}],
            output_config={"format": {"type": "json_schema", "schema": _strict(schema)},
                           **({"effort": self.effort} if self.effort else {})})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"Claude stopped before it had answered ({response.stop_reason})")
        usage = response.usage
        self.model = f"claude-api:{response.model}"
        self.last = {"cost_usd": round((usage.input_tokens * HAIKU_USD_IN + usage.output_tokens * HAIKU_USD_OUT) / 1e6, 6),
                     "wall_s": time.monotonic() - t0, "model": self.model, "input_tokens": usage.input_tokens,
                     "output_tokens": usage.output_tokens}
        return _answered(json.loads(next((b.text for b in response.content if b.type == "text"), "")))


def _answered(answer) -> dict:
    if not isinstance(answer, dict):
        raise RuntimeError("Claude gave no answer in the shape it was asked for")
    return answer


def _strict(schema: dict) -> dict:
    """A schema as structured outputs take it: every object closed, and no array limits, so whoever
    asks keeps to those itself."""
    if schema.get("type") == "object":
        return {**schema, "additionalProperties": False,
                "properties": {k: _strict(v) for k, v in schema.get("properties", {}).items()}}
    if schema.get("type") == "array":
        return {k: (_strict(v) if k == "items" else v) for k, v in schema.items() if k not in ("maxItems", "minItems")}
    return schema
