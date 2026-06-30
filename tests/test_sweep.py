"""UC3 sweep: command detection, deterministic source listing, per-source dedup/skip/
failure handling, and #force."""
import asyncio

import pytest

from agentnotes import pipeline as P
from agentnotes.dedup import ProcessedIndex, normalize_url
from agentnotes.ingest.telegram import _is_sweep_command


@pytest.mark.parametrize("text, is_sweep", [
    ("#phd 整理現有", True),
    ("#phd sync", True),
    ("整理現有 #phd", True),
    ("整理現有", True),                       # works even before topic resolution
    ("#phd", False),
    ("#phd asynchronous", False),            # R1: no ASCII-substring hijack
    ("#phd let's sync up", False),
    ("#phd sweep the floor", False),
    ("#phd 整理現有的論文", False),          # extra words -> not exact
    ("#phd https://youtu.be/x", False),
    ("#phd https://youtu.be/x please sync this", False),  # URL message never a sweep
])
def test_is_sweep_command(text, is_sweep):
    assert _is_sweep_command(text) is is_sweep


def _patch_cli(monkeypatch, sources, notebook_id="NB1"):
    monkeypatch.setattr(P.nlm, "find_notebook_id", lambda title, **kw: notebook_id)
    monkeypatch.setattr(P.nlm, "list_sources", lambda nb, **kw: list(sources))


SOURCES = [
    {"id": "s1", "title": "Paper One", "type": "youtube",
     "url": "https://youtu.be/aaa", "status": "ready"},
    {"id": "s2", "title": "Paper Two (file)", "type": "file", "status": "ready"},
    {"id": "s3", "title": "Still Processing", "type": "youtube",
     "url": "https://youtu.be/ccc", "status": "processing"},
]


def test_first_pass_processes_ready_skips_not_ready(cfg, registry, fake_agents, monkeypatch):
    _patch_cli(monkeypatch, SOURCES)
    idx = ProcessedIndex(base_dir=None)
    r = asyncio.run(P.run_sweep("sw-a", cfg, registry, idx, "phd"))
    assert r.ok
    assert "共 3 筆" in r.message and "尚未就緒" in r.message and "新產 2" in r.message
    assert idx.lookup_key("phd", normalize_url("https://youtu.be/aaa")) is not None
    assert idx.lookup_key("phd", "nbsrc:s2") is not None


def test_rerun_is_idempotent(cfg, registry, fake_agents, monkeypatch):
    _patch_cli(monkeypatch, SOURCES)
    idx = ProcessedIndex(base_dir=None)
    asyncio.run(P.run_sweep("sw-b1", cfg, registry, idx, "phd"))
    r = asyncio.run(P.run_sweep("sw-b2", cfg, registry, idx, "phd"))
    assert "新產 0" in r.message and "跳過 2" in r.message


def test_source_already_done_via_url_job_is_skipped(cfg, registry, fake_agents, monkeypatch):
    _patch_cli(monkeypatch, SOURCES)
    idx = ProcessedIndex(base_dir=None)
    idx.record("phd", "https://www.youtube.com/watch?v=aaa", "https://notion.so/prev")
    r = asyncio.run(P.run_sweep("sw-c", cfg, registry, idx, "phd"))
    assert "新產 1" in r.message and "跳過 1" in r.message


def test_missing_notebook_fails_honestly(cfg, registry, fake_agents, monkeypatch):
    monkeypatch.setattr(P.nlm, "find_notebook_id", lambda title, **kw: None)
    r = asyncio.run(P.run_sweep("sw-d", cfg, registry, ProcessedIndex(base_dir=None), "phd"))
    assert not r.ok and "找不到筆記本" in r.message


def test_empty_notebook(cfg, registry, fake_agents, monkeypatch):
    _patch_cli(monkeypatch, [])
    r = asyncio.run(P.run_sweep("sw-e", cfg, registry, ProcessedIndex(base_dir=None), "phd"))
    assert "新產 0" in r.message and "沒有新的要做" in r.message


@pytest.mark.parametrize("src, key", [
    ({"id": "z9", "url": "", "title": "t"}, "nbsrc:z9"),
    ({"id": "z9", "url": "https://youtu.be/aaa", "title": "t"}, normalize_url("https://youtu.be/aaa")),
])
def test_existing_source_key(src, key):
    assert P.existing_source(src).key == key


def test_malformed_source_without_id_is_skipped(cfg, registry, fake_agents, monkeypatch):
    _patch_cli(monkeypatch, [
        {"title": "no id", "status": "ready"},
        {"id": "ok1", "title": "Has id", "type": "file", "status": "ready"},
    ])
    r = asyncio.run(P.run_sweep("sw-f", cfg, registry, ProcessedIndex(base_dir=None), "phd"))
    assert "新產 1" in r.message and r.ok


def test_per_source_failure_counted_not_recorded_then_retried(cfg, registry, fake_agents, monkeypatch):
    two = [
        {"id": "g1", "title": "GOODSRC", "type": "youtube",
         "url": "https://youtu.be/good", "status": "ready"},
        {"id": "b1", "title": "BADSRC", "type": "youtube",
         "url": "https://youtu.be/bad", "status": "ready"},
    ]
    _patch_cli(monkeypatch, two)
    fake_agents.fail_marker = "BADSRC"  # gate A fails for the source whose title is BADSRC
    idx = ProcessedIndex(base_dir=None)
    r = asyncio.run(P.run_sweep("sw-g", cfg, registry, idx, "phd"))
    assert "新產 1" in r.message and "失敗 1" in r.message and not r.ok
    assert idx.lookup_key("phd", normalize_url("https://youtu.be/good")) is not None
    assert idx.lookup_key("phd", normalize_url("https://youtu.be/bad")) is None

    fake_agents.fail_marker = None  # retry: now everything succeeds
    r2 = asyncio.run(P.run_sweep("sw-g2", cfg, registry, idx, "phd"))
    assert "新產 1" in r2.message and "跳過 1" in r2.message


def test_force_redoes_recorded_source(cfg, registry, fake_agents, monkeypatch):
    one = [{"id": "f1", "title": "Forced", "type": "youtube",
            "url": "https://youtu.be/fff", "status": "ready"}]
    _patch_cli(monkeypatch, one)
    idx = ProcessedIndex(base_dir=None)
    asyncio.run(P.run_sweep("sw-h", cfg, registry, idx, "phd"))
    r = asyncio.run(P.run_sweep("sw-h2", cfg, registry, idx, "phd", force=True))
    assert "新產 1" in r.message and "跳過 0" in r.message
