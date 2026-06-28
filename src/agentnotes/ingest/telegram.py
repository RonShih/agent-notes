"""Telegram adapter: getUpdates long-polling + sendMessage.

Standalone process (separate from the Claude Code Telegram plugin), so it talks
to the Bot API directly with its own dedicated bot token. Only one process may
long-poll a given bot at a time.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import httpx

from ..config import STATE_DIR
from .base import IncomingJob, InputAdapter, extract_urls

log = logging.getLogger("agentnotes.telegram")


class TelegramAdapter(InputAdapter):
    name = "telegram"

    def __init__(
        self,
        token: str,
        allowed_chat_ids: frozenset[int] = frozenset(),
        *,
        poll_timeout: int = 50,
    ) -> None:
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is empty")
        self._base = f"https://api.telegram.org/bot{token}"
        self._allowed = allowed_chat_ids
        self._poll_timeout = poll_timeout
        self._offset_path = STATE_DIR / "telegram_offset"
        self._offset: int | None = self._load_offset()
        # read timeout must exceed the long-poll timeout
        self._client = httpx.AsyncClient(timeout=poll_timeout + 15)

    def _load_offset(self) -> int | None:
        try:
            return int(self._offset_path.read_text().strip())
        except (FileNotFoundError, ValueError):
            return None

    def _commit_offset(self, offset: int) -> None:
        """Advance + persist the confirmed offset. Called only after an update's jobs
        are done, so a crash mid-job re-delivers the update instead of dropping it."""
        self._offset = offset
        try:
            self._offset_path.parent.mkdir(parents=True, exist_ok=True)
            self._offset_path.write_text(str(offset))
        except OSError as e:
            log.warning("could not persist telegram offset: %s", e)

    def _allowed_chat(self, chat_id: int) -> bool:
        return not self._allowed or chat_id in self._allowed

    async def _get_updates(self) -> list[dict]:
        params: dict = {"timeout": self._poll_timeout, "allowed_updates": '["message"]'}
        if self._offset is not None:
            params["offset"] = self._offset
        try:
            r = await self._client.get(f"{self._base}/getUpdates", params=params)
            r.raise_for_status()
            return r.json().get("result", [])
        except httpx.HTTPError as e:
            log.warning("getUpdates failed: %s", e)
            return []

    async def poll(self) -> AsyncIterator[IncomingJob]:
        """Yield one IncomingJob per URL found in allowed incoming messages.

        The offset is committed (persisted) only AFTER an update's jobs have been
        consumed — the generator resumes past each `yield` once the caller finishes
        handling that job — giving at-least-once delivery across crashes (H2).
        """
        while True:
            updates = await self._get_updates()
            for upd in updates:
                next_offset = upd["update_id"] + 1
                msg = upd.get("message")
                if not msg:
                    self._commit_offset(next_offset)
                    continue
                chat_id = msg.get("chat", {}).get("id")
                if chat_id is None or not self._allowed_chat(chat_id):
                    if chat_id is not None:
                        log.info("ignoring message from non-allowed chat %s", chat_id)
                    self._commit_offset(next_offset)
                    continue
                text = msg.get("text", "") or msg.get("caption", "")
                urls = extract_urls(text)
                if not urls:
                    if text:
                        await self.send_reply(
                            str(chat_id),
                            "請傳一個影片或論文的連結（http/https）給我，我會整理成中文分段報告寫進 Notion。",
                        )
                    self._commit_offset(next_offset)
                    continue
                for url in urls:
                    yield IncomingJob(
                        chat_id=str(chat_id),
                        message_id=str(msg.get("message_id")),
                        url=url,
                        source_text=text,
                    )
                # all jobs for this update have been handled by the caller
                self._commit_offset(next_offset)

    async def _send(self, chat_id: str, text: str, reply_to: str | None = None) -> None:
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if reply_to:
            payload["reply_to_message_id"] = int(reply_to)
        try:
            r = await self._client.post(f"{self._base}/sendMessage", json=payload)
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("sendMessage failed: %s", e)

    async def send_progress(self, chat_id: str, text: str) -> None:
        await self._send(chat_id, text)

    async def send_reply(self, chat_id: str, text: str, reply_to: str | None = None) -> None:
        await self._send(chat_id, text, reply_to)

    async def aclose(self) -> None:
        await self._client.aclose()
