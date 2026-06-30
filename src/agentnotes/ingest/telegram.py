"""Telegram adapter: getUpdates long-polling + sendMessage.

Standalone process (separate from the Claude Code Telegram plugin), so it talks
to the Bot API directly with its own dedicated bot token. Only one process may
long-poll a given bot at a time.
"""
from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator

import httpx

from ..config import STATE_DIR
from ..topics import TopicRegistry, extract_tags, normalize
from .base import IncomingJob, InputAdapter, extract_urls

log = logging.getLogger("agentnotes.telegram")

# The Telegram Bot API can only download files up to 20 MB via getFile.
TELEGRAM_MAX_DOWNLOAD = 20 * 1024 * 1024

# Attachment types NotebookLM can ingest as file sources. Accept by MIME or extension.
_ACCEPTED_MIME = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",  # .docx
    "text/plain",
    "text/markdown",
}
_ACCEPTED_EXT = (".pdf", ".docx", ".txt", ".md")


def _accepted_doc(document: dict) -> bool:
    mime = (document.get("mime_type") or "").lower()
    name = (document.get("file_name") or "").lower()
    return mime in _ACCEPTED_MIME or name.endswith(_ACCEPTED_EXT)


# "Sweep existing notebook" (UC3) command keywords, compared after normalize().
_SWEEP_KEYWORDS = {"整理現有", "整理既有", "補齊", "sweep", "sync"}


def _is_sweep_command(text: str) -> bool:
    """True if the message (minus its #tags) IS exactly a sweep command.

    Exact match, not substring: otherwise ASCII keywords like 'sync'/'sweep' would fire
    inside ordinary words ('asynchronous', 'sweep the floor') and — since callers check
    this before the URL branch — could hijack a real URL message. A URL-bearing message
    can never equal a keyword, so it can never be mistaken for a sweep.
    """
    body = text or ""
    for tag in extract_tags(body):
        body = body.replace(f"#{tag}", "")
    return normalize(body) in {normalize(k) for k in _SWEEP_KEYWORDS}


class TelegramAdapter(InputAdapter):
    name = "telegram"

    def __init__(
        self,
        token: str,
        allowed_chat_ids: frozenset[int] = frozenset(),
        *,
        registry: TopicRegistry,
        poll_timeout: int = 50,
    ) -> None:
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is empty")
        self._base = f"https://api.telegram.org/bot{token}"
        self._file_base = f"https://api.telegram.org/file/bot{token}"
        self._allowed = allowed_chat_ids
        self._registry = registry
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

    async def _resolve_topic_or_prompt(self, chat_id, msg, text: str, *, kind: str
                                       ) -> str | None:
        """Resolve the #topic tag; if missing/ambiguous, reply with the menu and None.

        A source needs an unambiguous topic, else we'd pollute a RAG corpus.
        """
        topic, err = self._registry.resolve_message(text)
        if topic is not None:
            return topic
        hint = (
            "你標了不只一個 topic，請只標一個。\n"
            if err == "ambiguous"
            else f"{kind}要放哪個 topic？\n"
        )
        await self.send_reply(
            str(chat_id), hint + self._registry.menu_text(),
            reply_to=str(msg.get("message_id")),
        )
        return None

    async def _download_document(self, document: dict) -> tuple[str, str]:
        """getFile + download an attachment to .state/downloads. Returns (path, name)."""
        file_id = document["file_id"]
        r = await self._client.get(f"{self._base}/getFile", params={"file_id": file_id})
        r.raise_for_status()
        tg_path = r.json()["result"]["file_path"]
        dr = await self._client.get(f"{self._file_base}/{tg_path}")
        dr.raise_for_status()
        name = (document.get("file_name") or os.path.basename(tg_path) or "file").replace("/", "_")
        dest_dir = STATE_DIR / "downloads"
        dest_dir.mkdir(parents=True, exist_ok=True)
        uid = document.get("file_unique_id") or file_id
        dest = dest_dir / f"{uid}__{name}"
        dest.write_bytes(dr.content)
        return str(dest), name

    async def poll(self) -> AsyncIterator[IncomingJob]:
        """Yield one IncomingJob per URL or accepted attachment in allowed messages.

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
                document = msg.get("document")

                # ---- attachment (PDF/DOCX/TXT/MD) branch ----
                if document:
                    async for job in self._handle_document(chat_id, msg, text, document):
                        yield job
                    self._commit_offset(next_offset)
                    continue

                # ---- URL branch (a URL always wins over a command keyword) ----
                urls = extract_urls(text)
                if urls:
                    topic = await self._resolve_topic_or_prompt(chat_id, msg, text, kind="這個連結")
                    if topic is not None:
                        force = any(normalize(t) == "force" for t in extract_tags(text))
                        for url in urls:
                            yield IncomingJob(
                                chat_id=str(chat_id),
                                message_id=str(msg.get("message_id")),
                                url=url,
                                source_text=text,
                                topic=topic,
                                force=force,
                            )
                    self._commit_offset(next_offset)
                    continue

                # ---- "整理現有" command branch (UC3: sweep existing notebook) ----
                if _is_sweep_command(text):
                    topic = await self._resolve_topic_or_prompt(
                        chat_id, msg, text, kind="這個指令")
                    if topic is not None:
                        force = any(normalize(t) == "force" for t in extract_tags(text))
                        yield IncomingJob(
                            chat_id=str(chat_id),
                            message_id=str(msg.get("message_id")),
                            url="",
                            source_text=text,
                            topic=topic,
                            force=force,
                            command="sweep",
                        )
                    self._commit_offset(next_offset)
                    continue

                # ---- nothing actionable ----
                if text:
                    await self.send_reply(
                        str(chat_id),
                        "請傳一個影片或論文的連結（http/https）給我，我會整理成中文分段報告寫進 Notion。\n\n"
                        + self._registry.menu_text(),
                    )
                self._commit_offset(next_offset)

    async def _handle_document(self, chat_id, msg, text: str, document: dict
                               ) -> AsyncIterator[IncomingJob]:
        """Validate, download, and yield a job for an attachment (or reply on failure)."""
        if not _accepted_doc(document):
            await self.send_reply(
                str(chat_id),
                "這個檔案類型我看不懂，目前支援 PDF / DOCX / TXT / MD。",
                reply_to=str(msg.get("message_id")),
            )
            return
        topic = await self._resolve_topic_or_prompt(chat_id, msg, text, kind="這個檔案")
        if topic is None:
            return
        size = document.get("file_size") or 0
        if size > TELEGRAM_MAX_DOWNLOAD:
            await self.send_reply(
                str(chat_id),
                "這個檔案太大了（超過 20MB，Telegram 機器人無法下載）。請改傳連結，或先壓縮/拆分。",
                reply_to=str(msg.get("message_id")),
            )
            return
        try:
            file_path, file_name = await self._download_document(document)
        except (httpx.HTTPError, OSError, KeyError, ValueError) as e:
            log.warning("download failed for document in chat %s: %s", chat_id, e)
            await self.send_reply(
                str(chat_id),
                "下載這個檔案時失敗，已停下（不會回你假結果）。請再傳一次或改傳連結。",
                reply_to=str(msg.get("message_id")),
            )
            return
        force = any(normalize(t) == "force" for t in extract_tags(text))
        yield IncomingJob(
            chat_id=str(chat_id),
            message_id=str(msg.get("message_id")),
            url="",
            source_text=text,
            topic=topic,
            force=force,
            file_path=file_path,
            file_name=file_name,
        )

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
