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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import notebooklm_cli as nlm
from .agent import run_builder, run_evaluator
from .config import JOBS_DIR, Config
from .contract import Contract
from .dedup import ProcessedIndex, file_digest, normalize_url
from .evaluators import (
    NOTION_EVALUATOR_PROMPT,
    PAGE_BODY_BEGIN,
    PAGE_BODY_END,
    REPORT_EVALUATOR_PROMPT,
    check_notion_fetch,
    check_report_text,
    parse_verdict,
)
from .topics import TopicRegistry

log = logging.getLogger("agentnotes.pipeline")

# Each topic has its own shared NotebookLM notebook (see topics.json). Within a
# notebook, every request adds its source and asks questions scoped to just that
# source (-s) to avoid cross-source contamination.

# Match notion.so / www.notion.so / app.notion.com page links. Stop at whitespace,
# closing paren/bracket, or markdown emphasis chars so we don't swallow a trailing ** .
_NOTION_URL_RE = re.compile(r"https://(?:www\.|app\.)?notion\.(?:so|com)/[^\s)\]*]+")
# A Notion database id echoed back by the builder after auto-creating a topic's DB:
# "database_id = 32-hex" or a dashed UUID. Anchored on the word "database" so a page
# id in the same reply can't be mistaken for the DB id.
_DB_ID_RE = re.compile(
    r"database[_ ]?id[^0-9a-fA-F]{0,12}([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27})",
    re.IGNORECASE,
)


def _extract_notion_url(text: str) -> str | None:
    m = _NOTION_URL_RE.search(text or "")
    if not m:
        return None
    # strip any trailing markdown/sentence punctuation the regex didn't exclude
    return m.group(0).rstrip("*_.,;:)]>\"'")


def _extract_db_id(text: str) -> str | None:
    m = _DB_ID_RE.search(text or "")
    return m.group(1) if m else None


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
    duplicate: bool = False  # True == skipped because this (topic, url) was done before


def _job_dir(job_id: str) -> Path:
    return JOBS_DIR / job_id


def _report_prompt(report_path: Path, notebook_name: str, *, url: str | None = None,
                   file_path: str | None = None, file_title: str | None = None,
                   source_id: str | None = None) -> str:
    if source_id:
        # The source is ALREADY in the notebook (UC3 sweep): never add it, just scope to it.
        source_line = f"來源（已在「{notebook_name}」筆記本內）：{file_title or source_id}"
        add_step = (
            f"2. 這個來源**已經在筆記本裡了，絕對不要再 `source add`**。它的 source id = {source_id}"
            "（以下記為 SRC）。"
        )
        ident = "source id"
    elif file_path:
        title_opt = f' --title "{file_title}"' if file_title else ""
        source_line = f"來源檔案（本地路徑，已由機器人下載）：{file_path}"
        add_step = (
            "2. **先**用 `notebooklm source list -n NB --json` 看這個檔案是不是已經是來源（比對檔名/標題）。\n"
            f'   - 若**尚未加入**：用 `notebooklm source add "{file_path}" --type file -n NB{title_opt}` '
            "把這個檔案加進筆記本。\n"
            "   - 若**已存在**同一個檔案：不要再 add，直接重用那筆既有來源，避免疊出重複來源。"
        )
        ident = "檔名/標題"
    else:
        source_line = f"來源連結：{url}"
        add_step = (
            "2. **先**用 `notebooklm source list -n NB --json` 看這個 URL 是不是已經是筆記本裡的來源。\n"
            "   - 若**已存在**（同一個 URL）：不要再 add，直接重用那筆既有來源，避免在筆記本裡疊出重複來源。\n"
            f'   - 若**不存在**：才用 `notebooklm source add "{url}" -n NB` 把這次的來源加進「{notebook_name}」。'
        )
        ident = "URL/標題"
    return f"""請用 notebooklm skill 處理這個來源，產出一份「網誌式」繁體中文報告。

{source_line}

### 重要：這個 topic 的來源集中在同一個 NotebookLM 筆記本「{notebook_name}」（不要每次開新筆記本）
1. 先 `notebooklm list --json`，找出標題剛好等於「{notebook_name}」的筆記本，取得其 id（記為 NB）。
   - 只有在**完全找不到**時，才用 `notebooklm create "{notebook_name}"` 建立它（只建這一次，之後一律重用）。
{add_step}
3. 用 `notebooklm source list -n NB --json` 找出這個來源對應的 source id（記為 SRC，對{ident}確認是這次這筆）。
   若來源還在處理中，先 `notebooklm source wait -n NB` 等就緒。
4. **NotebookLM 預設會「勾選筆記本裡所有來源」，所以每一次提問都一定要加 `-s SRC` 把範圍鎖死在這次的來源**
   （例：`notebooklm ask -n NB -s SRC --json "..."`）。**只要有任何一次 ask 漏了 `-s`，就會把其他來源也讀進去、
   造成汙染**——絕對不要依賴 NotebookLM 的預設勾選，一律用 `-s SRC` 明確限定。問幾個能涵蓋全文重點的問題，
   取得帶引用的答案；同一篇報告的每一次 ask 都要帶同一個 `-s SRC`。
5. 依這些（只來自 SRC 這一個來源的）有來源依據的答案，寫成報告；報告內容**不得**摻入筆記本裡其他來源的東西。

### 報告格式（重點：要好讀，多用條列與重點標示，不要整段密密麻麻）
- 全部**繁體中文**。
- 開頭一個 `#` 標題；內容**逐主題整理**（非逐字稿），用 `##` 把不同主題分類，至少 3 個 `##` 段落。
- **每個 `##` 段落的寫法**：先用 1～2 句話的引導句點出本段重點，接著**善用 markdown 條列**讓人好讀：
  - **有順序/步驟/排名**的內容用**有序清單**（`1.` `2.` `3.`）。
  - **並列的要點/特色/比較**用**無序清單**（`-`）。
  - 關鍵詞、數字、專有名詞用 `**粗體**` 標出來，方便掃讀。
  - 清單項目力求精簡（一項一個重點），需要時可用「**詞：說明**」的格式。
- 不要從頭到尾都是長段落，也不要每一句都變成一條清單；段落引導句 + 條列重點的混合最好讀。
- 若 notebooklm 需要重新登入或回傳空白/錯誤，**絕不編造內容**；直接如實寫出失敗原因（標題就寫成失敗報告）。

把最終 markdown 報告完整寫入這個檔案（覆蓋寫入）：{report_path}
完成後回我一行：報告字數與 ## 段落數。"""


def _notion_prompt(report_path: Path, db_id: str, db_title: str, parent_page_id: str,
                   source_ref: str, title_hint: str) -> str:
    if db_id:
        db_clause = f"把報告新增為這個資料庫的一頁：database_id = {db_id}。"
    else:
        where = (
            f"在這個 parent page（id = {parent_page_id}）底下"
            if parent_page_id
            else "在我授權的 parent page 底下"
        )
        db_clause = (
            f"若還沒有標題為「{db_title}」的資料庫，請{where}用 notion-create-database 建一個"
            f"，標題就用「{db_title}」（屬性：標題 Title、來源 URL、建立時間 Date），"
            "然後把報告新增為其中一頁。"
            "建完後請在回覆中明確寫出 database_id（格式：`database_id = <id>`）。"
        )
    return f"""請先 Read 這個檔案的完整內容：{report_path}

然後用 Notion MCP 把它建成一頁 Notion 文章。{db_clause}
- 頁面標題用報告的 # 標題（若無則用：{title_hint}）。
- 「來源」屬性填：{source_ref}
- **頁面最前面的第一個區塊，要放一個 Notion 原生的「Table of contents（目錄）」block**，
  讓讀者可點擊跳到各 `##` 段落、提升可讀性。這要用 Notion 真正的目錄區塊（會自動依標題產生），
  不是手打的連結清單。若不確定 Notion-flavored markdown 的目錄區塊語法，
  先讀 MCP 資源 `notion://docs/enhanced-markdown-spec` 取得正確寫法。
- 目錄之後，內文要保留 markdown 的 ## 分段結構（用 Notion 的 heading blocks，目錄才抓得到）。
- **報告裡的條列要轉成 Notion 原生的清單區塊**：`1. 2. 3.` → numbered list、`-`/`*` → bulleted list，
  `**粗體**` → bold；**不要**把清單壓平成一整段純文字。目標是讓 Notion 頁面用標題、清單、粗體呈現，
  讀者一眼就能掃到重點。

完成後**務必**在回覆最後附上該頁的完整 Notion 連結（https://www.notion.so/...）。"""


@dataclass
class Source:
    """One thing to turn into a report: a URL, an uploaded file, or a source already in
    the notebook. Captures the three things that differ between them — the dedup key, the
    human ref (Notion 來源 + logs), and the builder-A prompt — so the evidence-gated core
    (_run_source) stays single-sourced."""
    key: str          # dedup key in the per-topic ProcessedIndex
    ref: str          # shown as the Notion 來源 property and in logs
    eval_ref: str     # what the report evaluator is told the source is
    _prompt: Callable[[Path, str], str]

    def report_prompt(self, report_path: Path, notebook_name: str) -> str:
        return self._prompt(report_path, notebook_name)


def url_source(url: str) -> Source:
    return Source(normalize_url(url), url, url,
                  lambda rp, nb: _report_prompt(rp, nb, url=url))


def file_source(file_path: str, file_name: str | None) -> Source:
    ref = file_name or file_path
    return Source(file_digest(file_path), ref, ref,
                  lambda rp, nb: _report_prompt(rp, nb, file_path=file_path, file_title=file_name))


def existing_source(src: dict) -> Source:
    """A source already in the notebook (UC3). Keyed by its URL when it has one (so it
    dedups against a URL job for the same link), else by its NotebookLM source id."""
    sid = src["id"]
    title = src.get("title") or sid
    url = src.get("url")
    key = normalize_url(url) if url else f"nbsrc:{sid}"
    return Source(key, title, title,
                  lambda rp, nb: _report_prompt(rp, nb, source_id=sid, file_title=title))


async def _run_source(job_id: str, source: Source, cfg: Config, registry: TopicRegistry,
                      topic: str, title_hint: str, *, force: bool,
                      index: ProcessedIndex) -> PipelineResult:
    """The evidence-gated core: build a report for ONE source, write it to Notion, and
    report success only once BOTH gates pass. Shared by URL/file jobs and the sweep."""
    # ---------- Dedup: already done for this topic? (skip unless #force) ----------
    if not force:
        prev = index.lookup_key(topic, source.key)
        if prev:
            log.info("[%s] duplicate; skipping (topic=%s)", job_id, topic)
            return PipelineResult(
                True,
                "這篇在「{}」之前已經處理過了，直接給你上次的結果：\n{}\n（要重新產生請在訊息加 #force）".format(
                    topic, prev.get("notion_url", "")
                ),
                notion_url=prev.get("notion_url"),
                duplicate=True,
            )

    job_dir = _job_dir(job_id)
    contract = Contract.create(job_dir)
    report_path = job_dir / "report.md"
    notebook_name = registry.notebook(topic)

    # ---------- Step A: build the report ----------
    log.info("[%s] builder A: notebooklm report (notebook=%s, source=%s)",
             job_id, notebook_name, source.ref)
    await run_builder(source.report_prompt(report_path, notebook_name))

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
            REPORT_EVALUATOR_PROMPT.format(report_path=report_path, source_url=source.eval_ref)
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
    db_id = registry.notion_db_id(topic)
    log.info("[%s] builder B: write to Notion (topic=%s, db=%s)",
             job_id, topic, db_id or "<auto-create>")
    b = await run_builder(
        _notion_prompt(report_path, db_id, registry.notion_db_title(topic),
                       cfg.notion_parent_page_id, source.ref, title_hint),
        with_notion=True,
    )
    # If this topic's DB was just auto-created, cache its id so future jobs reuse it
    # instead of building a duplicate DB.
    if not db_id:
        new_db_id = _extract_db_id(b.text)
        if new_db_id:
            registry.set_notion_db_id(topic, new_db_id)
        else:
            log.warning("[%s] could not parse a new database_id from builder reply", job_id)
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
    # Record only after a fully-verified success, so a failed/retried job is never
    # mistaken for "already done".
    index.record_key(topic, source.key, notion_url, source.ref)
    return PipelineResult(
        True,
        f"✅ 完成！中文分段報告已寫進 Notion：\n{notion_url}",
        notion_url=notion_url,
    )


async def run_pipeline(job_id: str, url: str, cfg: Config, registry: TopicRegistry,
                       topic: str, title_hint: str = "未命名報告", *,
                       force: bool = False, index: ProcessedIndex | None = None,
                       file_path: str | None = None, file_name: str | None = None
                       ) -> PipelineResult:
    """Process ONE new source — a URL, or an uploaded file — end-to-end."""
    index = index if index is not None else ProcessedIndex.load()
    source = file_source(file_path, file_name) if file_path else url_source(url)
    return await _run_source(job_id, source, cfg, registry, topic, title_hint,
                             force=force, index=index)


async def run_sweep(job_id: str, cfg: Config, registry: TopicRegistry,
                    index: ProcessedIndex, topic: str, *, force: bool = False
                    ) -> PipelineResult:
    """UC3: process every not-yet-exported source already in this topic's notebook.

    Python lists the sources deterministically (no LLM), then runs the same evidence-gated
    core per source; each source dedups on its own key so the sweep is re-runnable.
    """
    notebook_name = registry.notebook(topic)
    try:
        nb_id = nlm.find_notebook_id(notebook_name)
    except nlm.NotebookLMError as e:
        return PipelineResult(False, f"⚠️ 無法讀取 NotebookLM：{e}")
    if not nb_id:
        return PipelineResult(
            False, f"⚠️ 找不到筆記本「{notebook_name}」——這個 topic 目前還沒有任何來源。")
    try:
        sources = nlm.list_sources(nb_id)
    except nlm.NotebookLMError as e:
        return PipelineResult(False, f"⚠️ 無法列出「{notebook_name}」的來源：{e}")

    # Only sources that are ready AND have an id can be processed; anything else
    # (still processing, errored, or malformed) is skipped, not silently mis-handled.
    ready = [s for s in sources if s.get("status") == "ready" and s.get("id")]
    not_ready = len(sources) - len(ready)
    new: list[tuple[str, str]] = []
    skipped = 0
    failed: list[tuple[str, str]] = []

    for i, s in enumerate(ready, start=1):
        source = existing_source(s)
        title = s.get("title") or source.key
        res = await _run_source(f"{job_id}-{i}", source, cfg, registry, topic,
                                title_hint=title, force=force, index=index)
        if res.duplicate:
            skipped += 1
        elif res.ok:
            new.append((title, res.notion_url or ""))
        else:
            failed.append((title, res.message))

    lines = [f"📚 整理「{topic}」既有來源：共 {len(sources)} 筆"]
    if not_ready:
        lines.append(f"（{not_ready} 筆尚未就緒（處理中/錯誤），已略過）")
    lines.append(f"新產 {len(new)}、跳過 {skipped}、失敗 {len(failed)}")
    for t, u in new:
        lines.append(f"✅ {t}\n{u}")
    for t, m in failed:
        lines.append(f"⚠️ {t}：{(m.splitlines() or [''])[0]}")
    if not new and not failed:
        lines.append("（沒有新的要做——可能都匯出過了，或筆記本是空的）")
    return PipelineResult(ok=(not failed), message="\n".join(lines))


def _fail_msg(contract: Contract) -> str:
    reason = contract.first_failure_note() or "未知原因"
    return f"⚠️ 沒有成功（已停在未完成狀態，不會回你假連結）。\n原因：{reason}"
