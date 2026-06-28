"""Central config: paths + env. No secrets are hard-coded here."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Project root = two levels up from this file (src/agentnotes/config.py -> project/)
ROOT = Path(__file__).resolve().parents[2]
JOBS_DIR = ROOT / "jobs"
CLAUDE_DIR = ROOT / ".claude"
STATE_DIR = ROOT / ".state"  # durable runtime state (telegram offset, etc.)


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (no dependency). Does not overwrite existing env vars."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    telegram_allowed_chat_ids: frozenset[int]
    notion_parent_page_id: str
    notion_database_id: str
    report_min_cjk_chars: int
    report_min_headers: int

    @classmethod
    def load(cls) -> "Config":
        _load_dotenv(ROOT / ".env")
        raw_ids = os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "").strip()
        ids = frozenset(
            int(x) for x in raw_ids.split(",") if x.strip().lstrip("-").isdigit()
        )
        return cls(
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_allowed_chat_ids=ids,
            notion_parent_page_id=os.environ.get("NOTION_PARENT_PAGE_ID", "").strip(),
            notion_database_id=os.environ.get("NOTION_DATABASE_ID", "").strip(),
            report_min_cjk_chars=int(os.environ.get("REPORT_MIN_CJK_CHARS", "400")),
            report_min_headers=int(os.environ.get("REPORT_MIN_HEADERS", "3")),
        )
