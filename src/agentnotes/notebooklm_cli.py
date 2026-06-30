"""Thin, deterministic wrapper over the notebooklm CLI for the bits Python drives
itself (no LLM needed): finding a notebook by title and listing its sources.

Used by the "sweep existing notebook" flow (UC3): Python lists the topic notebook's
sources so it can dedup per-source and decide which still need a Notion page, then the
agent generates each report. Source-adding and report-writing still go through the
agent/skill — only the read-only listing is done here.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys

log = logging.getLogger("agentnotes.notebooklm_cli")

DEFAULT_TIMEOUT_S = 120.0


class NotebookLMError(Exception):
    """A notebooklm CLI call failed, timed out, or returned unparseable output."""


def _run_json(args: list[str], timeout: float) -> dict:
    cmd = [sys.executable, "-m", "notebooklm", *args, "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise NotebookLMError(f"notebooklm {' '.join(args)} 逾時（{int(timeout)}s）") from e
    except OSError as e:
        raise NotebookLMError(f"無法執行 notebooklm CLI：{e}") from e
    if r.returncode != 0:
        raise NotebookLMError(
            f"notebooklm {' '.join(args)} 失敗（rc={r.returncode}）：{r.stderr.strip()[-300:]}"
        )
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError as e:
        raise NotebookLMError(f"notebooklm {' '.join(args)} 回傳非 JSON") from e


def find_notebook_id(title: str, *, timeout: float = DEFAULT_TIMEOUT_S) -> str | None:
    """Return the id of the notebook whose title EXACTLY equals `title`, or None."""
    data = _run_json(["list"], timeout)
    for nb in data.get("notebooks", []):
        if nb.get("title") == title:
            return nb.get("id")
    return None


def list_sources(notebook_id: str, *, timeout: float = DEFAULT_TIMEOUT_S) -> list[dict]:
    """Return the notebook's sources (each: id, title, type, url, status, ...)."""
    data = _run_json(["source", "list", "-n", notebook_id], timeout)
    return data.get("sources", [])
