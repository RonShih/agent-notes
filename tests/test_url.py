"""Notion URL extraction must not swallow trailing markdown/punctuation."""
import pytest

from agentnotes.pipeline import _extract_notion_url


@pytest.mark.parametrize("text, expected", [
    ("看這裡 **https://www.notion.so/38d5fc56c439815cb9d5ebb5a4ea43d1**",
     "https://www.notion.so/38d5fc56c439815cb9d5ebb5a4ea43d1"),
    ("連結：https://www.notion.so/abc123).", "https://www.notion.so/abc123"),
    ("done https://app.notion.com/p/xyz789", "https://app.notion.com/p/xyz789"),
    ("[頁面](https://notion.so/page-42)", "https://notion.so/page-42"),
    ("no url here", None),
])
def test_extract_notion_url(text, expected):
    assert _extract_notion_url(text) == expected
