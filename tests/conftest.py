"""Shared pytest fixtures — the reusable backbone for the test suite.

Everything offline lives here so individual test files stay short and a new test just
asks for the fixtures it needs:

* ``cfg`` / ``registry`` / ``index`` — in-memory config, topic registry, dedup index.
* ``good_report`` — a report that passes the deterministic gate (>=400 CJK, >=3 ``##``).
* ``fake_agents`` — installs fake builder/evaluator into the pipeline and returns a
  controller (``AgentControl``) to steer gate outcomes and read the builder call count.
* ``poll_once`` — drives ``TelegramAdapter.poll()`` over a single crafted update with no
  network, returning ``(jobs, calls)``.
* ``make_update`` / ``make_message`` — tiny Telegram update/message builders.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from agentnotes import pipeline as P
from agentnotes.agent import AgentRun
from agentnotes.config import Config
from agentnotes.dedup import ProcessedIndex
from agentnotes.evaluators import PAGE_BODY_BEGIN, PAGE_BODY_END
from agentnotes.ingest.telegram import TelegramAdapter
from agentnotes.topics import TopicRegistry

# A report long enough (>=400 CJK) with >=3 "##" headers to pass check_report_text.
GOOD_REPORT = (
    "# 一份合格的測試報告\n\n"
    + ("這是一段足夠長的繁體中文內容，用於通過確定性結構檢查。" * 15)
    + "\n\n## 第一段\n" + ("內容說明。" * 30)
    + "\n\n## 第二段\n" + ("內容說明。" * 30)
    + "\n\n## 第三段\n" + ("內容說明。" * 30) + "\n"
)


@pytest.fixture
def good_report() -> str:
    return GOOD_REPORT


@pytest.fixture
def cfg() -> Config:
    return Config(
        telegram_bot_token="x",
        telegram_allowed_chat_ids=frozenset(),
        notion_parent_page_id="",
        report_min_cjk_chars=400,
        report_min_headers=3,
    )


def make_registry(*, cache: dict | None = None) -> TopicRegistry:
    """Two-topic registry (phd + ai-agent). Pass cache to pre-seed Notion db ids."""
    return TopicRegistry(
        defs={
            "phd": {"aliases": ["phd"], "notebook": "(AgentNote) PhD study",
                    "notion_db_title": "NotebookLM 報告 - PhD Study"},
            "ai-agent": {"aliases": ["ai"], "notebook": "(AgentNote) AI agent",
                         "notion_db_title": "NotebookLM 報告 - AI agent"},
        },
        cache=dict(cache or {"phd": "db_phd", "ai-agent": "db_ai"}),
        cache_path=None,
    )


@pytest.fixture
def registry() -> TopicRegistry:
    return make_registry()


@pytest.fixture
def index() -> ProcessedIndex:
    return ProcessedIndex(base_dir=None)  # in-memory, never touches real .state


class AgentControl:
    """Knobs for the fake builder/evaluator installed by the ``fake_agents`` fixture.

    Defaults make a clean run succeed. Tweak before calling the pipeline:
      * ``gate_a_ok`` / ``gate_b_ok`` — flip a gate's verdict.
      * ``gate_a_text`` / ``gate_b_text`` — return this exact evaluator reply (full
        control, e.g. to test verdict parsing or page-body markers).
      * ``fail_marker`` — if this string appears in the gate-A evaluator prompt, that
        one source fails gate A (used to fail a single source mid-sweep).
      * ``write_report`` — whether builder A actually writes report.md.
      * ``builder_calls`` — read-only count of builder invocations.
    """

    def __init__(self) -> None:
        self.gate_a_ok = True
        self.gate_b_ok = True
        self.gate_a_text: str | None = None
        self.gate_b_text: str | None = None
        self.fail_marker: str | None = None
        self.write_report = True
        self.builder_calls = 0


@pytest.fixture
def fake_agents(monkeypatch) -> AgentControl:
    ctl = AgentControl()

    async def builder(prompt, **kw):
        ctl.builder_calls += 1
        if "Notion MCP" in prompt:  # builder B: pretend a Notion page was created
            return AgentRun("已建立頁面：https://www.notion.so/deadbeefcafe", None, False)
        if ctl.write_report:  # builder A: write the report to the path named in the prompt
            m = re.search(r"(/\S+report\.md)", prompt)
            if m:
                from pathlib import Path
                p = Path(m.group(1))
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(GOOD_REPORT, encoding="utf-8")
        return AgentRun("報告 OK", None, False)

    async def evaluator(prompt, **kw):
        if "notion-fetch" in prompt or PAGE_BODY_BEGIN in prompt:  # gate B
            if ctl.gate_b_text is not None:
                return AgentRun(ctl.gate_b_text, None, False)
            if ctl.gate_b_ok:
                return AgentRun(f"PASS：完整\n{PAGE_BODY_BEGIN}\n{GOOD_REPORT}\n{PAGE_BODY_END}",
                                None, False)
            return AgentRun(f"FAIL：頁面空白\n{PAGE_BODY_BEGIN}\n{PAGE_BODY_END}", None, False)
        # gate A
        if ctl.gate_a_text is not None:
            return AgentRun(ctl.gate_a_text, None, False)
        if ctl.fail_marker and ctl.fail_marker in prompt:
            return AgentRun("FAIL：來源讀不到", None, False)
        return AgentRun("PASS：報告 OK" if ctl.gate_a_ok else "FAIL：不合格", None, False)

    monkeypatch.setattr(P, "run_builder", builder)
    monkeypatch.setattr(P, "run_evaluator", evaluator)
    return ctl


# --------- Telegram poll() driver (no network) ---------

class _StopDrive(Exception):
    """poll()'s second _get_updates raises this to end a single-batch drive."""


def make_message(**fields) -> dict:
    base = {"message_id": 10, "chat": {"id": 123}}
    base.update(fields)
    return base


def make_update(update_id: int = 7, **message_fields) -> dict:
    return {"update_id": update_id, "message": make_message(**message_fields)}


@pytest.fixture
def poll_once():
    """Drive poll() over ONE crafted update. Returns (jobs, calls).

    calls = {"replies": [...], "commits": [...], "downloads": int}. Pass allowed= to set
    the chat allowlist and download= to override the attachment downloader.
    """
    def _run(registry, update, *, allowed=frozenset(), download=None):
        adapter = TelegramAdapter("x:y", allowed, registry=registry)
        calls = {"replies": [], "commits": [], "downloads": 0}
        batches = [[update]]

        async def fake_get_updates():
            if batches:
                return batches.pop(0)
            raise _StopDrive()

        async def fake_send_reply(chat_id, text, reply_to=None):
            calls["replies"].append(text)

        async def fake_download(document):
            calls["downloads"] += 1
            name = document.get("file_name", "f")
            return (f"/tmp/dl/{name}", name)

        adapter._get_updates = fake_get_updates
        adapter.send_reply = fake_send_reply
        adapter._commit_offset = lambda off: calls["commits"].append(off)
        adapter._download_document = download or fake_download

        async def drive():
            jobs = []
            gen = adapter.poll()
            try:
                while True:
                    jobs.append(await gen.__anext__())
            except (_StopDrive, StopAsyncIteration):
                pass
            finally:
                await gen.aclose()
                await adapter.aclose()
            return jobs

        return asyncio.run(drive()), calls

    return _run
