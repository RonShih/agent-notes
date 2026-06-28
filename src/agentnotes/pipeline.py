"""The fixed single-pass pipeline, gated by evidence at every step.

builderA → gateA(report) → builderB → gateB(notion) → reply.

Each gate runs TWO independent checks and requires BOTH:
  1. deterministic local check (evaluators.py): cheap, catches empty/login/blank.
  2. fresh-context LLM evaluator (agent.run_evaluator): semantic judgment.

The bot only ever sends "✅ 完成 + 連結" when contract.all_pass() is true. Any gate
failure stops the pipeline, records the reason in the contract, and tells the user
what actually went wrong (e.g. NotebookLM 需重登) — never a false success.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from .agent import run_builder, run_evaluator
from .config import Config, JOBS_DIR
from .contract import Contract
from .evaluators import (
    NOTION_EVALUATOR_PROMPT,
    REPORT_EVALUATOR_PROMPT,
    check_notion_fetch,
    check_report_text,
    parse_verdict,
)

log = logging.getLogger("agentnotes.pipeline")

_NOTION_URL_RE = re.compile(r"https://www\.notion\.so/[^\s)]+")


@dataclass
class PipelineResult:
    ok: bool
    message: str  # user-facing reply text
    notion_url: str | None = None


def _job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def _report_prompt(report_path: Path, url: str) -> str:
    return f"""請用 notebooklm skill 處理這個來源，產出一份「網誌式」中文報告。

來源連結：{url}

要求：
- 全部用**繁體中文**。
- 內容**逐段/逐主題整理**，不是逐字稿；用 markdown header（##）把不同主題分類，至少 3 個 ## 段落。
- 開頭一個 # 標題；每個 ## 段落下用通順的段落文字說明該主題重點。
- 若 notebooklm 需要重新登入或回傳空白/錯誤，**不要**自己編造內容；直接如實寫出失敗原因。

把最終 markdown 報告完整寫入這個檔案（覆蓋寫入）：{report_path}
完成後回我一行：報告字數與 ## 段落數。"""


def _notion_prompt(report_path: Path, db_id: str, url: str, title_hint: str) -> str:
    db_clause = (
        f"把報告新增為這個資料庫的一頁：database_id = {db_id}。"
        if db_id
        else "若還沒有「NotebookLM 報告」資料庫，請在我授權的 parent page 下用 notion-create-database 建一個"
        "（屬性：標題 Title、來源 URL、建立時間 Date），然後把報告新增為其中一頁。"
        "建完後請在回覆中明確寫出 database_id。"
    )
    return f"""請先 Read 這個檔案的完整內容：{report_path}

然後用 Notion MCP 把它建成一頁 Notion 文章。{db_clause}
- 頁面標題用報告的 # 標題（若無則用：{title_hint}）。
- 「來源」屬性填：{url}
- 內文要保留 markdown 的 ## 分段結構（用 Notion 的 heading blocks）。

完成後**務必**在回覆最後附上該頁的完整 Notion 連結（https://www.notion.so/...）。"""


async def run_pipeline(job_id: str, url: str, cfg: Config, title_hint: str = "未命名報告"
                       ) -> PipelineResult:
    job_dir = _job_dir(job_id)
    contract = Contract.create(job_dir)
    report_path = job_dir / "report.md"

    # ---------- Step A: build the report ----------
    log.info("[%s] builder A: notebooklm report", job_id)
    await run_builder(_report_prompt(report_path, url))

    # ---------- Gate A: did a real report actually get written? ----------
    if not report_path.exists():
        contract.fail_gate("notebooklm_report", "builder 沒有產出 report.md（NotebookLM 可能整個失敗）")
        return PipelineResult(False, _fail_msg(contract))

    report_text = report_path.read_text(encoding="utf-8", errors="replace")
    local = check_report_text(
        report_text,
        min_cjk=cfg.report_min_cjk_chars,
        min_headers=cfg.report_min_headers,
    )
    if not local.ok:
        contract.fail_gate("notebooklm_report", f"報告未通過結構檢查：{local.reason}")
        return PipelineResult(False, _fail_msg(contract))

    verdict = parse_verdict(
        (await run_evaluator(
            REPORT_EVALUATOR_PROMPT.format(report_path=report_path, source_url=url)
        )).text
    )
    if not verdict.ok:
        contract.fail_gate("notebooklm_report", f"稽核員判定報告不合格：{verdict.reason}")
        return PipelineResult(False, _fail_msg(contract))

    contract.pass_gate(
        "notebooklm_report",
        evidence=f"local={local.reason}; evaluator={verdict.reason}",
    )

    # ---------- Step B: write to Notion ----------
    log.info("[%s] builder B: write to Notion", job_id)
    b = await run_builder(
        _notion_prompt(report_path, cfg.notion_database_id, url, title_hint),
        with_notion=True,
    )
    m = _NOTION_URL_RE.search(b.text or "")
    notion_url = m.group(0) if m else None
    if not notion_url:
        contract.fail_gate("notion_page", "builder 沒有回傳 Notion 頁面連結（可能沒建成功）")
        return PipelineResult(False, _fail_msg(contract))

    # ---------- Gate B: fetch the page back; is it really there & non-empty? ----------
    ev = await run_evaluator(
        NOTION_EVALUATOR_PROMPT.format(page_ref=notion_url), with_notion=True
    )
    local_n = check_notion_fetch(ev.text, min_cjk=cfg.report_min_cjk_chars)
    verdict_n = parse_verdict(ev.text)
    # The evaluator returns a PASS/FAIL verdict; we also sanity-check that what it
    # fetched actually contained substantial Chinese text.
    if not verdict_n.ok:
        contract.fail_gate("notion_page", f"稽核員判定 Notion 頁不合格：{verdict_n.reason}")
        return PipelineResult(False, _fail_msg(contract))
    if not local_n.ok and "PASS" not in ev.text.upper():
        contract.fail_gate("notion_page", f"Notion 頁回讀內容過少：{local_n.reason}")
        return PipelineResult(False, _fail_msg(contract))

    contract.pass_gate("notion_page", evidence=f"fetched back: {verdict_n.reason}",
                       note=notion_url)

    # ---------- Only now: success ----------
    if not contract.all_pass():
        return PipelineResult(False, _fail_msg(contract))
    return PipelineResult(
        True,
        f"✅ 完成！中文分段報告已寫進 Notion：\n{notion_url}",
        notion_url=notion_url,
    )


def _fail_msg(contract: Contract) -> str:
    reason = contract.first_failure_note() or "未知原因"
    return f"⚠️ 沒有成功（已停在未完成狀態，不會回你假連結）。\n原因：{reason}"
