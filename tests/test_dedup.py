"""Duplicate prevention: URL normalization, content hashing, the index, and the
pipeline-level skip/record-on-success/#force behavior."""
import asyncio

import pytest

from agentnotes import pipeline as P
from agentnotes.dedup import ProcessedIndex, file_digest, normalize_url


@pytest.mark.parametrize("a, b, same", [
    ("https://youtu.be/abc123", "https://www.youtube.com/watch?v=abc123", True),
    ("https://ex.com/a?utm_source=x&id=7", "https://ex.com/a?id=7", True),
    ("https://youtu.be/abc123?si=track", "https://youtu.be/abc123", True),
    ("https://www.ex.com/a/#sec", "https://ex.com/a", True),
    ("http://ex.com/a", "https://ex.com/a", True),
    ("https://youtu.be/aaa", "https://youtu.be/bbb", False),
    ("https://ex.com/a?id=7", "https://ex.com/a?id=8", False),
])
def test_normalize_url(a, b, same):
    assert (normalize_url(a) == normalize_url(b)) is same


def test_file_digest_is_content_keyed(tmp_path):
    p1 = tmp_path / "paper.pdf"
    p1.write_bytes(b"%PDF-1.4 fake")
    p2 = tmp_path / "renamed.pdf"
    p2.write_bytes(b"%PDF-1.4 fake")  # same bytes, different name
    p3 = tmp_path / "other.pdf"
    p3.write_bytes(b"%PDF-1.4 different")
    assert file_digest(str(p1)) == file_digest(str(p2))
    assert file_digest(str(p1)) != file_digest(str(p3))


def test_index_url_roundtrip_with_normalization():
    idx = ProcessedIndex(base_dir=None)
    assert idx.lookup("phd", "https://youtu.be/x") is None
    idx.record("phd", "https://youtu.be/x", "https://notion.so/p1")
    assert idx.lookup("phd", "https://www.youtube.com/watch?v=x")["notion_url"] == "https://notion.so/p1"
    assert idx.lookup("ai-agent", "https://youtu.be/x") is None  # per-topic isolation


def test_index_persists_to_disk(tmp_path):
    i1 = ProcessedIndex(base_dir=tmp_path)
    i1.record("phd", "https://ex.com/paper?utm_source=z", "https://notion.so/p2")
    assert (tmp_path / "phd.json").exists()
    i2 = ProcessedIndex(base_dir=tmp_path)  # fresh instance reads disk
    assert i2.lookup("phd", "https://ex.com/paper")["notion_url"] == "https://notion.so/p2"


def test_file_index_roundtrip(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(b"bytes")
    idx = ProcessedIndex(base_dir=None)
    assert idx.lookup_file("phd", str(p)) is None
    idx.record_file("phd", str(p), "https://notion.so/fp")
    assert idx.lookup_file("phd", str(p))["notion_url"] == "https://notion.so/fp"


def test_set_db_id_empty_noop():
    idx = ProcessedIndex(base_dir=None)
    idx.record("phd", "https://x", "u")
    before = idx.lookup("phd", "https://x")
    idx.record("phd", "https://x", "u")  # idempotent
    assert idx.lookup("phd", "https://x") == before


# ---- pipeline-level dedup ----

def test_url_job_records_then_skips(cfg, registry, fake_agents):
    idx = ProcessedIndex(base_dir=None)
    url = "https://youtu.be/dedup1"
    r1 = asyncio.run(P.run_pipeline("t-d-1", url, cfg, registry, "phd", index=idx))
    assert r1.ok and not r1.duplicate and r1.notion_url
    assert fake_agents.builder_calls >= 2
    assert idx.lookup("phd", url) is not None

    fake_agents.builder_calls = 0
    r2 = asyncio.run(P.run_pipeline("t-d-2", url, cfg, registry, "phd", index=idx))
    assert r2.duplicate and r2.ok and r2.notion_url == r1.notion_url
    assert fake_agents.builder_calls == 0  # builder never invoked on a duplicate


def test_force_bypasses_skip(cfg, registry, fake_agents):
    idx = ProcessedIndex(base_dir=None)
    url = "https://youtu.be/dedup2"
    asyncio.run(P.run_pipeline("t-d-3", url, cfg, registry, "phd", index=idx))
    fake_agents.builder_calls = 0
    r = asyncio.run(P.run_pipeline("t-d-4", url, cfg, registry, "phd", force=True, index=idx))
    assert not r.duplicate and r.ok and fake_agents.builder_calls >= 2


def test_file_job_dedups_on_content(cfg, registry, fake_agents, tmp_path):
    fp = tmp_path / "thesis.pdf"
    fp.write_bytes(b"%PDF thesis")
    idx = ProcessedIndex(base_dir=None)
    r1 = asyncio.run(P.run_pipeline("t-f-1", "", cfg, registry, "phd",
                                    index=idx, file_path=str(fp), file_name="thesis.pdf"))
    assert r1.ok and idx.lookup_file("phd", str(fp)) is not None
    fake_agents.builder_calls = 0
    r2 = asyncio.run(P.run_pipeline("t-f-2", "", cfg, registry, "phd",
                                    index=idx, file_path=str(fp), file_name="thesis.pdf"))
    assert r2.duplicate and fake_agents.builder_calls == 0


def test_failed_job_is_not_recorded_and_retries(cfg, registry, fake_agents):
    idx = ProcessedIndex(base_dir=None)
    url = "https://youtu.be/willfail"
    fake_agents.gate_b_ok = False  # Notion page comes back blank -> gate B fails
    r = asyncio.run(P.run_pipeline("t-fail-1", url, cfg, registry, "phd", index=idx))
    assert not r.ok and not r.duplicate
    assert idx.lookup("phd", url) is None  # a failure must stay retriable

    fake_agents.gate_b_ok = True
    r2 = asyncio.run(P.run_pipeline("t-fail-2", url, cfg, registry, "phd", index=idx))
    assert r2.ok and not r2.duplicate
