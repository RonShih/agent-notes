"""Topic routing: tag extraction, alias-normalized resolution, db-id cache."""
import json

import pytest

from agentnotes.pipeline import _extract_db_id
from agentnotes.topics import TOPICS_FILE, TopicRegistry, extract_tags

DEFS = {
    "ai-agent": {"aliases": ["ai", "agent", "ai agent", "ai-agent"],
                 "notebook": "(AgentNote) AI agent",
                 "notion_db_title": "NotebookLM 報告 - AI agent"},
    "phd": {"aliases": ["phd", "phd study", "博士", "論文"],
            "notebook": "(AgentNote) PhD study",
            "notion_db_title": "NotebookLM 報告 - PhD Study"},
}


def reg(cache=None, cache_path=None):
    return TopicRegistry(defs=DEFS, cache=dict(cache or {}), cache_path=cache_path)


@pytest.mark.parametrize("text, tags", [
    ("#ai https://x.org", ["ai"]),
    ("https://x.org #phd", ["phd"]),
    ("#ai #phd x", ["ai", "phd"]),
    ("https://x.org", []),
])
def test_extract_tags(text, tags):
    assert extract_tags(text) == tags


@pytest.mark.parametrize("tag, topic", [
    ("ai-agent", "ai-agent"), ("ai", "ai-agent"), ("AI_Agent", "ai-agent"),
    ("aiagent", "ai-agent"), ("博士", "phd"), ("crypto", None),
])
def test_resolve_alias(tag, topic):
    assert reg().resolve(tag) == topic


@pytest.mark.parametrize("text, expected", [
    ("#phd 看這個 https://x", ("phd", None)),
    ("https://x", (None, "missing")),
    ("#crypto https://x", (None, "missing")),
    ("#ai #phd https://x", (None, "ambiguous")),
    ("#ai #agent https://x", ("ai-agent", None)),  # same topic twice is fine
])
def test_resolve_message(text, expected):
    assert reg().resolve_message(text) == expected


def test_db_id_cache_roundtrip_on_disk(tmp_path):
    cache_path = tmp_path / "topic_dbs.json"
    r1 = reg(cache_path=cache_path)
    assert r1.notion_db_id("phd") == ""
    r1.set_notion_db_id("phd", "abc123")
    assert r1.notion_db_id("phd") == "abc123"
    assert json.loads(cache_path.read_text())["phd"] == "abc123"
    # a fresh registry reading the committed defs + this cache sees it
    r2 = TopicRegistry.load(defs_path=TOPICS_FILE, cache_path=cache_path)
    assert r2.notion_db_id("phd") == "abc123"


def test_set_db_id_empty_does_not_clobber():
    r = reg(cache={"phd": "x"})
    r.set_notion_db_id("phd", "")
    assert r.notion_db_id("phd") == "x"


@pytest.mark.parametrize("text, expected", [
    ("已建立。database_id = 0123456789abcdef0123456789abcdef",
     "0123456789abcdef0123456789abcdef"),
    ("database_id: 5f4a7cfd-defa-41e7-8fc3-b66a52985b4c",
     "5f4a7cfd-defa-41e7-8fc3-b66a52985b4c"),
    ("頁面連結 https://www.notion.so/abcdef0123456789abcdef0123456789", None),
])
def test_extract_db_id(text, expected):
    assert _extract_db_id(text) == expected


def test_accessors_and_menu():
    r = reg()
    assert r.notebook("phd") == "(AgentNote) PhD study"
    assert r.notion_db_title("ai-agent") == "NotebookLM 報告 - AI agent"
    menu = r.menu_text()
    assert "#ai-agent" in menu and "#phd" in menu
