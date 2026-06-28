"""Entry point: poll Telegram → run the evidence-gated pipeline → reply.

Run:  python -m agentnotes.main      (PYTHONPATH=src, or installed via pip -e .)
launchd keeps it alive; see deploy/com.ron.agentnotes.plist.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from .config import Config, ROOT
from .ingest.base import IncomingJob
from .ingest.telegram import TelegramAdapter
from .pipeline import run_pipeline

log = logging.getLogger("agentnotes")


def _job_id(job: IncomingJob) -> str:
    return f"{int(time.time())}-{job.chat_id}-{job.message_id}"


def _title_hint(job: IncomingJob) -> str:
    text = (job.source_text or "").replace(job.url, "").strip()
    return text[:60] if text else "未命名報告"


def _log_progress(job_id: str, line: str) -> None:
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    with (ROOT / "PROGRESS.md").open("a", encoding="utf-8") as f:
        f.write(f"- {stamp} | {job_id} | {line}\n")


async def handle_job(adapter: TelegramAdapter, cfg: Config, job: IncomingJob) -> None:
    job_id = _job_id(job)
    log.info("dispatch job %s url=%s", job_id, job.url)
    await adapter.send_progress(
        job.chat_id, f"收到連結，開始用 NotebookLM 整理中文分段報告…\n{job.url}"
    )
    try:
        result = await run_pipeline(job_id, job.url, cfg, title_hint=_title_hint(job))
    except Exception as e:  # never crash the loop on one bad job
        log.exception("job %s crashed", job_id)
        _log_progress(job_id, f"{job.url} | EXCEPTION {e!r}")
        await adapter.send_reply(
            job.chat_id,
            f"⚠️ 處理時發生例外，已停下（不會回你假結果）。\n{type(e).__name__}: {e}",
            reply_to=job.message_id,
        )
        return

    _log_progress(
        job_id,
        f"{job.url} | {'OK ' + (result.notion_url or '') if result.ok else 'FAIL ' + result.message.replace(chr(10), ' ')}",
    )
    await adapter.send_reply(job.chat_id, result.message, reply_to=job.message_id)


async def amain() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = Config.load()
    if not cfg.telegram_bot_token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN 未設定。請複製 .env.example 成 .env 並填入新 bot 的 token。"
        )
    adapter = TelegramAdapter(cfg.telegram_bot_token, cfg.telegram_allowed_chat_ids)
    log.info("agent-notes up; polling Telegram. allowlist=%s",
             sorted(cfg.telegram_allowed_chat_ids) or "(open)")

    # Jobs run one at a time to avoid two NotebookLM/Playwright sessions colliding.
    try:
        async for job in adapter.poll():
            await handle_job(adapter, cfg, job)
    finally:
        await adapter.aclose()


def run() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    run()
