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
    PAGE_BODY_BEGIN,
    PAGE_BODY_END,
    REPORT_EVALUATOR_PROMPT,
    check_notion_fetch,
    check_report_text,
    parse_verdict,
)

log = logging.getLogger("agentnotes.pipeline")

# All sources go into one shared NotebookLM notebook; each request adds a source to it
# and asks questions scoped to just that source (-s) to avoid cross-source contamination.
NOTEBOOK_NAME = "給 Agent Note"

# Match notion.so / www.notion.so / app.notion.com page links. Stop at whitespace,
# closing paren/bracket, or markdown emphasis chars so we don't swallow a trailing ** .
_NOTION_URL_RE = re.compile(r"https://(?:www\.|app\.)?notion\.(?:so|com)/[^\s)\]*]+")


def _extract_notion_url(text: str) -> str | None:
    m = _NOTION_URL_RE.search(text or "")
    if not m:
        return None
    # strip any trailing markdown/sentence punctuation the regex didn't exclude
    return m.group(0).rstrip("*_.,;:)]>\"'")


def _split_verdict_body(text: str) -> tuple[str, str]:
    """Split a Gate-B evaluator reply into (verdict_part, page_body).

    verdict_part = everything before PAGE_BODY_BEGIN (so an echoed body can't flip the
    verdict). page_body = text between the markers (empty if markers are missing, which
    makes the deterministic check fail closed — we won't pass a page we couldn't read).
    """
    t = text or ""
    if PAGE_BODY_BEGIN not in t:
        return t, ""
    verdict_part, _, rest = t.partition(PAGE_BODY_BEGIN)
    body = rest.partition(PAGE_BODY_END)[0]
    return verdict_part, body


@dataclass
class PipelineResult:
    ok: bool
    message: str  # user-facing reply text
    notion_url: str | None = None


def _job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def _report_prompt(report_path: Path, url: str) -> str:
    return f"""請用 notebooklm skill 處理這個來源，產出一份「網誌式」繁體中文報告。

來源連結：{url}

### 重要：所有來源集中在同一個 NotebookLM 筆記本「{NOTEBOOK_NAME}」（不要每次開新筆記本）
1. 先 `notebooklm list --json`，找出標題剛好等於「{NOTEBOOK_NAME}」的筆記本，取得其 id（記為 NB）。
   - 只有在**完全找不到**時，才用 `notebooklm create "{NOTEBOOK_NAME}"` 建立它（只建這一次，之後一律重用）。
2. 用 `notebooklm source add "{url}" -n NB` 把這次的來源加進「{NOTEBOOK_NAME}」。
3. 用 `notebooklm source list -n NB --json` 找出剛剛新增那筆來源的 source id（記為 SRC，對 URL/標題確認是這次這筆）。
   若來源還在處理中，先 `notebooklm source wait -n NB` 等就緒。
4. **提問務必加 `-s SRC` 把範圍鎖在這次新增的來源**（例：`notebooklm ask -n NB -s SRC --json "..."`），
   否則會被筆記本裡其他來源汙染。問幾個能涵蓋全文重點的問題，取得帶引用的答案。
5. 依這些有來源依據的答案，寫成報告。

### 報告格式
- 全部**繁體中文**。
- 開頭一個 `#` 標題；內容**逐主題整理**（非逐字稿），用 `##` 把不同主題分類，至少 3 個 `##` 段落，
  每段用通順段落文字說明該主題重點。
- 若 notebooklm 需要重新登入或回傳空白/錯誤，**絕不編造內容**；直接如實寫出失敗原因（標題就寫成失敗報告）。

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
- **頁面最前面的第一個區塊，要放一個 Notion 原生的「Table of contents（目錄）」block**，
  讓讀者可點擊跳到各 `##` 段落、提升可讀性。這要用 Notion 真正的目錄區塊（會自動依標題產生），
  不是手打的連結清單。若不確定 Notion-flavored markdown 的目錄區塊語法，
  先讀 MCP 資源 `notion://docs/enhanced-markdown-spec` 取得正確寫法。
- 目錄之後，內文要保留 markdown 的 ## 分段結構（用 Notion 的 heading blocks，目錄才抓得到）。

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
    notion_url = _extract_notion_url(b.text)
    if not notion_url:
        contract.fail_gate("notion_page", "builder 沒有回傳 Notion 頁面連結（可能沒建成功）")
        return PipelineResult(False, _fail_msg(contract))

    # ---------- Gate B: fetch the page back; is it really there & non-empty? ----------
    # The evaluator returns a verdict line PLUS the fetched page body between markers.
    # We parse the verdict from the verdict portion only, and run the DETERMINISTIC
    # check on the real page body — both must pass (no substring escape hatch).
    ev = await run_evaluator(
        NOTION_EVALUATOR_PROMPT.format(page_ref=notion_url), with_notion=True
    )
    verdict_text, page_body = _split_verdict_body(ev.text)
    verdict_n = parse_verdict(verdict_text)
    local_n = check_notion_fetch(page_body, min_cjk=cfg.report_min_cjk_chars)
    if not (verdict_n.ok and local_n.ok):
        reason = verdict_n.reason if not verdict_n.ok else local_n.reason
        contract.fail_gate("notion_page", f"Notion 閘未通過：{reason}")
        return PipelineResult(False, _fail_msg(contract))

    contract.pass_gate(
        "notion_page",
        evidence=f"verdict={verdict_n.reason}; body={local_n.reason}",
        note=notion_url,
    )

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
