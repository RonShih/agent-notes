"""agent.py: SDK wrapper behavior — result aggregation, the auth-failure mapping, and
the wall-clock timeout. `query` is monkeypatched so nothing spawns a real claude CLI."""
import asyncio
from types import SimpleNamespace

import pytest

from agentnotes import agent as A


def test_not_logged_in_is_mapped_to_actionable_error(monkeypatch):
    async def boom_query(**kw):
        # the exact cryptic exception the SDK raises when the spawned claude isn't logged in
        raise Exception("Claude Code returned an error result: success")
        yield  # unreachable, but makes this function an async generator

    monkeypatch.setattr(A, "query", boom_query)
    with pytest.raises(A.AgentError) as ei:
        asyncio.run(A.run_builder("hi"))
    msg = str(ei.value)
    assert "claude auth login" in msg and "未登入" in msg
    assert "returned an error result" in msg  # original cause preserved


def test_unrelated_error_is_not_swallowed(monkeypatch):
    async def boom_query(**kw):
        raise RuntimeError("disk on fire")
        yield

    monkeypatch.setattr(A, "query", boom_query)
    with pytest.raises(RuntimeError):  # not reclassified as AgentError
        asyncio.run(A.run_builder("hi"))


def test_aggregates_result_text_and_cost(monkeypatch):
    async def ok_query(**kw):
        yield SimpleNamespace(content=[SimpleNamespace(text="部分文字")],
                              result=None, total_cost_usd=None, is_error=False)
        yield SimpleNamespace(content=None, result="最終答案",
                              total_cost_usd=0.02, is_error=False)

    monkeypatch.setattr(A, "query", ok_query)
    run = asyncio.run(A.run_builder("hi"))
    assert run.text == "最終答案"  # prefers the ResultMessage .result
    assert run.cost_usd == 0.02 and run.is_error is False


def test_timeout_raises_step_timeout(monkeypatch):
    async def slow_query(**kw):
        await asyncio.sleep(5)
        yield SimpleNamespace(content=None, result="x", total_cost_usd=None, is_error=False)

    monkeypatch.setattr(A, "query", slow_query)
    monkeypatch.setenv("JOB_STEP_TIMEOUT_S", "0.1")
    with pytest.raises(A.StepTimeout):
        asyncio.run(A.run_builder("hi"))
