"""Regression: Notion URL extraction must not swallow trailing markdown.

A builder reply like "**<url>**" once leaked the trailing ** into the link sent
to the user. Run: python tests/test_url.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentnotes.pipeline import _extract_notion_url  # noqa: E402

CASES = {
    "看這裡 **https://www.notion.so/38d5fc56c439815cb9d5ebb5a4ea43d1**":
        "https://www.notion.so/38d5fc56c439815cb9d5ebb5a4ea43d1",
    "連結：https://www.notion.so/abc123).": "https://www.notion.so/abc123",
    "done https://app.notion.com/p/xyz789": "https://app.notion.com/p/xyz789",
    "[頁面](https://notion.so/page-42)": "https://notion.so/page-42",
    "no url here": None,
}

failures = []
for inp, exp in CASES.items():
    got = _extract_notion_url(inp)
    ok = got == exp
    print(f"  [{'PASS' if ok else 'FAIL'}] {got!r}")
    if not ok:
        failures.append((inp, exp, got))

if failures:
    print(f"❌ {len(failures)} failed: {failures}")
    sys.exit(1)
print("✅ notion url extraction OK")
