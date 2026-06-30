"""Entry point: poll Telegram → run the evidence-gated pipeline → reply.

Run:  python -m agentnotes.main      (PYTHONPATH=src, or installed via pip -e .)
launchd keeps it alive; see deploy/com.ron.agentnotes.plist.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

from .config import ROOT, Config
from .dedup import ProcessedIndex
from .ingest.base import IncomingJob
from .ingest.telegram import TelegramAdapter
from .pipeline import run_pipeline, run_sweep
from .topics import TopicRegistry, extract_tags

log = logging.getLogger("agentnotes")


def _job_id(job: IncomingJob) -> str:
    return f"{int(time.time())}-{job.chat_id}-{job.message_id}"


def _title_hint(job: IncomingJob) -> str:
    text = job.source_text or ""
    if job.url:
        text = text.replace(job.url, "")
    for tag in extract_tags(text):  # drop the "#topic" / "#force" tokens from the title
        text = text.replace(f"#{tag}", "")
    text = text.strip()
    if text:
        return text[:60]
    if job.file_name:  # attachment with only a tag as caption: fall back to filename
        return Path(job.file_name).stem[:60] or "未命名報告"
    return "未命名報告"


def _log_progress(job_id: str, line: str) -> None:
    stamp = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M")
    with (ROOT / "PROGRESS.md").open("a", encoding="utf-8") as f:
        f.write(f"- {stamp} | {job_id} | {line}\n")


async def handle_job(adapter: TelegramAdapter, cfg: Config, registry: TopicRegistry,
                     index: ProcessedIndex, job: IncomingJob) -> None:
    job_id = _job_id(job)

    # ---- UC3: "整理現有" — sweep the topic's existing notebook sources ----
    if job.command == "sweep":
        log.info("dispatch sweep %s topic=%s force=%s", job_id, job.topic, job.force)
        await adapter.send_progress(
            job.chat_id,
            f"開始整理「{job.topic}」筆記本裡既有的來源…（數量多會花一點時間）",
        )
        try:
            result = await run_sweep(job_id, cfg, registry, index, job.topic, force=job.force)
        except Exception as e:  # never crash the loop on one bad job
            log.exception("sweep %s crashed", job_id)
            _log_progress(job_id, f"{job.topic} | (sweep) | EXCEPTION {e!r}")
            await adapter.send_reply(
                job.chat_id,
                f"⚠️ 整理時發生例外，已停下（不會回你假結果）。\n{type(e).__name__}: {e}",
                reply_to=job.message_id,
            )
            return
        _log_progress(job_id, f"{job.topic} | (sweep) | {'OK' if result.ok else 'FAIL'}")
        await adapter.send_reply(job.chat_id, result.message, reply_to=job.message_id)
        return

    source_ref = job.url or job.file_name or "(檔案)"  # url for links, filename for uploads
    log.info("dispatch job %s topic=%s force=%s source=%s",
             job_id, job.topic, job.force, source_ref)
    kind = "檔案" if job.file_path else "連結"
    await adapter.send_progress(
        job.chat_id,
        f"收到{kind}（topic：{job.topic}），開始用 NotebookLM 整理中文分段報告…\n{source_ref}",
    )
    try:
        result = await run_pipeline(
            job_id, job.url, cfg, registry, job.topic, title_hint=_title_hint(job),
            force=job.force, index=index,
            file_path=job.file_path, file_name=job.file_name,
        )
    except Exception as e:  # never crash the loop on one bad job
        log.exception("job %s crashed", job_id)
        _log_progress(job_id, f"{job.topic} | {source_ref} | EXCEPTION {e!r}")
        await adapter.send_reply(
            job.chat_id,
            f"⚠️ 處理時發生例外，已停下（不會回你假結果）。\n{type(e).__name__}: {e}",
            reply_to=job.message_id,
        )
        return

    if result.duplicate:
        status = f"DUP {result.notion_url or ''}"
    elif result.ok:
        status = f"OK {result.notion_url or ''}"
    else:
        status = "FAIL " + result.message.replace(chr(10), " ")
    _log_progress(job_id, f"{job.topic} | {source_ref} | {status}")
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
    registry = TopicRegistry.load()
    index = ProcessedIndex.load()
    adapter = TelegramAdapter(
        cfg.telegram_bot_token, cfg.telegram_allowed_chat_ids, registry=registry
    )
    log.info("agent-notes up; polling Telegram. allowlist=%s topics=%s",
             sorted(cfg.telegram_allowed_chat_ids) or "(open)",
             list(registry.defs))

    # Jobs run one at a time to avoid two NotebookLM/Playwright sessions colliding.
    try:
        async for job in adapter.poll():
            await handle_job(adapter, cfg, registry, index, job)
    finally:
        await adapter.aclose()


def run() -> None:
    asyncio.run(amain())


if __name__ == "__main__":
    run()
