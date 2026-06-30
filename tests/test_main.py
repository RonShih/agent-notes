"""main.py helpers (_title_hint, _job_id) and handle_job dispatch."""
import asyncio

import pytest

from agentnotes import main as M
from agentnotes.ingest.base import IncomingJob
from agentnotes.pipeline import PipelineResult


@pytest.mark.parametrize("job, expected", [
    (IncomingJob("c", "m", "https://youtu.be/x", "看這個影片 #phd https://youtu.be/x", "phd"),
     "看這個影片"),
    (IncomingJob("c", "m", "", "#phd", "phd", file_path="/d/My Thesis.pdf",
                 file_name="My Thesis.pdf"), "My Thesis"),
    (IncomingJob("c", "m", "https://x", "https://x", "phd"), "未命名報告"),
])
def test_title_hint(job, expected):
    assert M._title_hint(job) == expected


def test_job_id_shape():
    j = IncomingJob("123", "9", "https://x", "https://x", "phd")
    assert M._job_id(j).endswith("-123-9")


class FakeAdapter:
    def __init__(self):
        self.progress = []
        self.replies = []

    async def send_progress(self, chat, text):
        self.progress.append((chat, text))

    async def send_reply(self, chat, text, reply_to=None):
        self.replies.append((chat, text, reply_to))


@pytest.fixture
def dispatch(monkeypatch, cfg, registry, index):
    """Returns (run, calls): run(job, *, pipeline_result|sweep_result|raises) dispatches
    handle_job with fakes and returns the FakeAdapter."""
    calls = {}
    monkeypatch.setattr(M, "_log_progress", lambda *a, **k: None)  # don't touch PROGRESS.md

    state = {"pipeline_result": PipelineResult(True, "done", notion_url="u"),
             "sweep_result": PipelineResult(True, "swept-summary"),
             "raises": False}

    async def fake_pipeline(job_id, url, c, r, topic, title_hint="未命名報告", *,
                            force=False, index=None, file_path=None, file_name=None):
        if state["raises"]:
            raise RuntimeError("kaboom")
        calls["pipeline"] = {"url": url, "topic": topic, "force": force,
                             "file_path": file_path, "file_name": file_name}
        return state["pipeline_result"]

    async def fake_sweep(job_id, c, r, idx, topic, *, force=False):
        calls["sweep"] = {"topic": topic, "force": force}
        return state["sweep_result"]

    monkeypatch.setattr(M, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(M, "run_sweep", fake_sweep)

    def run(job):
        calls.clear()
        a = FakeAdapter()
        asyncio.run(M.handle_job(a, cfg, registry, index, job))
        return a

    return run, calls, state


def test_normal_url_job_calls_pipeline(dispatch):
    run, calls, _ = dispatch
    a = run(IncomingJob("123", "9", "https://youtu.be/x", "https://youtu.be/x", "phd"))
    assert "pipeline" in calls and "sweep" not in calls
    assert calls["pipeline"]["url"] == "https://youtu.be/x" and calls["pipeline"]["file_path"] is None
    assert any("done" in t for _, t, _ in a.replies)


def test_file_job_threads_file_args(dispatch):
    run, calls, _ = dispatch
    run(IncomingJob("123", "9", "", "#phd", "phd", file_path="/d/t.pdf", file_name="t.pdf"))
    assert calls["pipeline"]["file_path"] == "/d/t.pdf" and calls["pipeline"]["file_name"] == "t.pdf"


def test_force_flag_forwarded(dispatch):
    run, calls, _ = dispatch
    run(IncomingJob("123", "9", "https://x", "https://x #force", "phd", force=True))
    assert calls["pipeline"]["force"] is True


def test_sweep_command_routes_to_run_sweep(dispatch):
    run, calls, _ = dispatch
    a = run(IncomingJob("123", "9", "", "#phd 整理現有", "phd", command="sweep"))
    assert "sweep" in calls and "pipeline" not in calls
    assert any("swept-summary" in t for _, t, _ in a.replies)


def test_duplicate_result_relayed(dispatch):
    run, calls, state = dispatch
    state["pipeline_result"] = PipelineResult(True, "已經處理過了", notion_url="u", duplicate=True)
    a = run(IncomingJob("123", "9", "https://x", "https://x", "phd"))
    assert any("已經處理過了" in t for _, t, _ in a.replies)


def test_exception_is_caught(dispatch):
    run, calls, state = dispatch
    state["raises"] = True
    a = run(IncomingJob("123", "9", "https://x", "https://x", "phd"))  # must not raise
    assert any("例外" in t for _, t, _ in a.replies)


def test_auth_error_message_reaches_user(monkeypatch, cfg, registry, index):
    """An AgentError (e.g. CLI not logged in) should surface a clear, actionable reply."""
    from agentnotes.agent import AgentError
    monkeypatch.setattr(M, "_log_progress", lambda *a, **k: None)

    async def raise_auth(*a, **k):
        raise AgentError("Claude CLI 可能未登入。請在終端機跑 `claude auth login`。")

    monkeypatch.setattr(M, "run_pipeline", raise_auth)
    a = FakeAdapter()
    asyncio.run(M.handle_job(a, cfg, registry, index,
                             IncomingJob("1", "2", "https://x", "https://x", "phd")))
    assert any("登入" in t for _, t, _ in a.replies)
