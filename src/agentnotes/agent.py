"""Thin wrapper over the Claude Agent SDK.

Two roles, deliberately separated so the evidence gate is structural:

* ``run_builder``   — CAN use Skill/Bash/Write/Edit + the Notion MCP. Does the work.
* ``run_evaluator`` — read-only (Read + notion-fetch), runs in a FRESH client/context
  each call, so it cannot "remember" that the builder claimed success — it has to look.

Auth: relies on the logged-in Claude Code subscription (2026-06-15 billing split).
We make sure ANTHROPIC_API_KEY is NOT injected so the SDK uses the subscription pool.

NOTE: field names below target claude_agent_sdk ~0.2.x. ``options_kwargs`` filters to
whatever ClaudeAgentOptions actually accepts in the installed version, so a minor
SDK rename degrades gracefully instead of crashing.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, query

from .config import ROOT

log = logging.getLogger("agentnotes.agent")

# Hard wall-clock cap per builder/evaluator step so a hung NotebookLM/Playwright/MCP
# call can never wedge the single-threaded bot forever (H1). NotebookLM research can be
# slow, so the default is generous; override with JOB_STEP_TIMEOUT_S.
DEFAULT_STEP_TIMEOUT_S = 900.0


class StepTimeout(Exception):
    """An agent step exceeded its wall-clock budget."""

# Tools the builder may use. "Skill" lets it invoke the notebooklm skill, which
# shells out to python via "Bash".
BUILDER_TOOLS = ["Skill", "Bash", "Read", "Write", "Edit", "Glob", "Grep"]
# Notion MCP tool names (server key "notion" -> mcp__notion__<tool>).
NOTION_WRITE_TOOLS = [
    "mcp__notion__notion-search",
    "mcp__notion__notion-create-database",
    "mcp__notion__notion-create-pages",
    "mcp__notion__notion-update-page",
    "mcp__notion__notion-fetch",
]
NOTION_READ_TOOLS = ["mcp__notion__notion-fetch"]
EVALUATOR_TOOLS = ["Read"]


def notion_mcp_servers() -> dict:
    """Notion MCP config from env. Hosted MCP defaults to mcp.notion.com.

    Auth: either the hosted server's OAuth (cached by the CLI) or a bearer token
    via NOTION_MCP_TOKEN. Left empty == rely on CLI's cached OAuth.
    """
    url = os.environ.get("NOTION_MCP_URL", "https://mcp.notion.com/mcp")
    headers: dict[str, str] = {}
    token = os.environ.get("NOTION_MCP_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return {"notion": {"type": "http", "url": url, "headers": headers}}


@dataclass
class AgentRun:
    text: str
    cost_usd: float | None
    is_error: bool


def _options_kwargs(**desired) -> dict:
    """Keep only kwargs the installed ClaudeAgentOptions actually accepts."""
    try:
        accepted = set(inspect.signature(ClaudeAgentOptions).parameters)
    except (TypeError, ValueError):
        return desired
    dropped = [k for k in desired if k not in accepted]
    if dropped:
        log.warning("ClaudeAgentOptions ignoring unsupported kwargs: %s", dropped)
    return {k: v for k, v in desired.items() if k in accepted}


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    return env


async def _run(
    prompt: str,
    *,
    allowed_tools: list[str],
    mcp_servers: dict | None,
    cwd: Path,
    system_append: str | None,
) -> AgentRun:
    opts = ClaudeAgentOptions(
        **_options_kwargs(
            allowed_tools=allowed_tools,
            mcp_servers=mcp_servers or {},
            permission_mode="bypassPermissions",  # unattended background bot
            cwd=str(cwd),
            setting_sources=["project"],  # load .claude/skills + .claude/agents
            system_prompt=(
                {"type": "preset", "preset": "claude_code", "append": system_append}
                if system_append
                else None
            ),
            env=_clean_env(),
        )
    )

    async def _consume() -> AgentRun:
        assistant_parts: list[str] = []
        final_result: str | None = None
        cost: float | None = None
        is_error = False
        async for msg in query(prompt=prompt, options=opts):
            # Assistant turns carry content blocks; the terminal ResultMessage carries
            # the authoritative final text in .result. Prefer .result, fall back to the
            # concatenated assistant text if the SDK omits it.
            content = getattr(msg, "content", None)
            if isinstance(content, list):
                for block in content:
                    t = getattr(block, "text", None)
                    if t:
                        assistant_parts.append(t)
            result = getattr(msg, "result", None)
            if result is not None:
                final_result = result if isinstance(result, str) else str(result)
            if getattr(msg, "total_cost_usd", None) is not None:
                cost = msg.total_cost_usd
            if getattr(msg, "is_error", False):
                is_error = True
        text = (final_result or "\n".join(assistant_parts)).strip()
        return AgentRun(text=text, cost_usd=cost, is_error=is_error)

    timeout = float(os.environ.get("JOB_STEP_TIMEOUT_S", DEFAULT_STEP_TIMEOUT_S))
    try:
        return await asyncio.wait_for(_consume(), timeout=timeout)
    except asyncio.TimeoutError as e:
        raise StepTimeout(
            f"agent 步驟超過 {int(timeout)} 秒未完成（可能 NotebookLM/Playwright/MCP 卡住）"
        ) from e


async def run_builder(prompt: str, *, cwd: Path = ROOT, with_notion: bool = False,
                      system_append: str | None = None) -> AgentRun:
    tools = list(BUILDER_TOOLS)
    mcp = None
    if with_notion:
        tools += NOTION_WRITE_TOOLS
        mcp = notion_mcp_servers()
    return await _run(prompt, allowed_tools=tools, mcp_servers=mcp, cwd=cwd,
                      system_append=system_append)


async def run_evaluator(prompt: str, *, cwd: Path = ROOT, with_notion: bool = False
                        ) -> AgentRun:
    """Fresh-context, read-only check. New query() => no builder memory carried in."""
    tools = list(EVALUATOR_TOOLS)
    mcp = None
    if with_notion:
        tools += NOTION_READ_TOOLS
        mcp = notion_mcp_servers()
    return await _run(prompt, allowed_tools=tools, mcp_servers=mcp, cwd=cwd,
                      system_append=None)
