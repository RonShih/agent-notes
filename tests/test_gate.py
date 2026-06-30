"""Gate logic: tolerant verdict parsing + Gate B running the deterministic check on the
real fetched page body (no substring escape hatch)."""
import asyncio

import pytest

from agentnotes import pipeline as P
from agentnotes.dedup import ProcessedIndex
from agentnotes.evaluators import PAGE_BODY_BEGIN, PAGE_BODY_END, parse_verdict


@pytest.mark.parametrize("text, ok", [
    ("PASS：好", True),
    ("FAIL：登入頁", False),
    ("好的，我看過了\nPASS：完整", True),          # preamble then PASS line
    ("**PASS**：完整", True),                       # bold
    ("我判定 PASS：好", True),                       # inline
    ("FAIL：頁面空白，無法 PASS", False),           # FAIL line mentioning the word PASS
    ("this is not a PASS, it's a FAIL", False),
    ("???", False),
    ("", False),
])
def test_parse_verdict(text, ok):
    assert parse_verdict(text).ok is ok


def _run_gate_b(cfg, registry, fake_agents, job_id, gate_b_text):
    fake_agents.gate_b_text = gate_b_text
    return asyncio.run(P.run_pipeline(
        job_id, "https://x.org/p", cfg, registry, "phd", index=ProcessedIndex(base_dir=None)))


def test_gateb_rejects_fail_verdict_with_pass_substring(cfg, registry, fake_agents):
    # The exact attack the naive version let through: verdict FAIL but text contains 'PASS'.
    r = _run_gate_b(cfg, registry, fake_agents, "t-gb-1",
                    f"FAIL：頁面空白，無法 PASS\n{PAGE_BODY_BEGIN}\n{PAGE_BODY_END}")
    assert not r.ok


def test_gateb_rejects_pass_verdict_with_empty_body(cfg, registry, fake_agents):
    r = _run_gate_b(cfg, registry, fake_agents, "t-gb-2",
                    f"PASS：看起來有寫\n{PAGE_BODY_BEGIN}\n{PAGE_BODY_END}")
    assert not r.ok


def test_gateb_accepts_pass_with_real_body(cfg, registry, fake_agents, good_report):
    r = _run_gate_b(cfg, registry, fake_agents, "t-gb-3",
                    f"PASS：分段完整\n{PAGE_BODY_BEGIN}\n{good_report}\n{PAGE_BODY_END}")
    assert r.ok and r.notion_url


def test_gateb_fails_closed_without_body_markers(cfg, registry, fake_agents):
    r = _run_gate_b(cfg, registry, fake_agents, "t-gb-4", "PASS：我覺得有寫進去（但沒附正文）")
    assert not r.ok
