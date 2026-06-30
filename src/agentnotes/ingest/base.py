"""Input-adapter interface. Telegram implements it now; Line plugs in later.

An adapter's job is narrow: yield incoming jobs (a chat + a URL), and let the
pipeline send progress / final replies back to the same chat.
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

# Permissive URL matcher; we only act on messages that contain at least one URL.
_URL_RE = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)


def extract_urls(text: str) -> list[str]:
    return _URL_RE.findall(text or "")


@dataclass(frozen=True)
class IncomingJob:
    chat_id: str
    message_id: str
    url: str  # the source URL; "" for an uploaded-file job
    source_text: str  # full original message text (for context / title hints)
    topic: str  # canonical topic key (which NotebookLM notebook + Notion DB to use)
    force: bool = False  # #force tag: bypass the duplicate-skip and re-process
    file_path: str | None = None  # local path of a downloaded attachment (PDF/DOCX/...)
    file_name: str | None = None  # original attachment filename (for title/source ref)
    command: str | None = None  # a non-source command, e.g. "sweep" (UC3), else None


class InputAdapter(ABC):
    """Source of jobs + sink for replies. One instance per channel."""

    name: str = "base"

    @abstractmethod
    def poll(self) -> AsyncIterator[IncomingJob]:
        """Async-iterate incoming jobs (one per URL-bearing message)."""
        raise NotImplementedError

    @abstractmethod
    async def send_progress(self, chat_id: str, text: str) -> None:
        """Best-effort interim status (no push needed)."""

    @abstractmethod
    async def send_reply(self, chat_id: str, text: str, reply_to: str | None = None) -> None:
        """Final reply (should trigger a device notification)."""
