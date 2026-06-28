"""Evidence checks. Two layers, both must pass a gate:

1. Deterministic local checks (this module, no network / no LLM): cheap, reliable
   structural backstop — CJK volume, section headers, login/error markers, emptiness.
2. A fresh-context LLM evaluator (see ``agent.py``) that semantically judges whether
   the artifact is a real per-paragraph Chinese report about the source, not an
   error page or a hallucinated stub.

The deterministic layer alone is enough to catch the dominant silent-failure modes
(empty report, NotebookLM login gate, blank Notion page), so it is fully unit-testable
offline without any external service.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Strings that indicate the automation hit a login wall or an error instead of a report.
_FAILURE_MARKERS = (
    "sign in",
    "log in",
    "login",
    "請登入",
    "登入 google",
    "storage_state",
    "session expired",
    "授權",
    "captcha",
    "rate limit",
    "something went wrong",
    "錯誤",
    "traceback (most recent call last)",
)

_CJK_RE = re.compile(r"[一-鿿]")
_HEADER_RE = re.compile(r"^#{1,6}\s+\S", re.MULTILINE)
_TITLE_RE = re.compile(r"^#{1,6}\s+(.*\S)", re.MULTILINE)

# An honest failure report (the builder is told to write these instead of fabricating)
# is well-formed Chinese with headers, so length/CJK checks pass — but its TITLE gives
# it away. Cheap, high-precision catch; the LLM evaluator is the semantic backstop.
_FAILURE_TITLE_MARKERS = (
    "失敗",
    "處理失敗",
    "無法產出",
    "無法存取",
    "未登入",
    "錯誤報告",
    "無法完成",
)


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    reason: str
    metrics: dict

    def __bool__(self) -> bool:  # allow `if check_report(...):`
        return self.ok


def count_cjk(text: str) -> int:
    return len(_CJK_RE.findall(text))


def count_headers(text: str) -> int:
    return len(_HEADER_RE.findall(text))


def find_failure_marker(text: str) -> str | None:
    low = text.lower()
    for m in _FAILURE_MARKERS:
        if m in low:
            return m
    return None


def check_report_text(
    text: str, *, min_cjk: int = 400, min_headers: int = 3
) -> CheckResult:
    """Deterministic gate for a NotebookLM report.

    Fails (keeping the contract at passes=false) on the real-world silent-failure
    modes: empty/whitespace, a login/error page masquerading as output, too little
    Chinese text, or too few section headers to be a categorized per-paragraph report.
    """
    stripped = (text or "").strip()
    cjk = count_cjk(stripped)
    headers = count_headers(stripped)
    metrics = {"chars": len(stripped), "cjk": cjk, "headers": headers}

    if not stripped:
        return CheckResult(False, "報告是空的（NotebookLM 可能回了空白）", metrics)

    title_match = _TITLE_RE.search(stripped)
    if title_match:
        title = title_match.group(1)
        for m in _FAILURE_TITLE_MARKERS:
            if m in title:
                return CheckResult(
                    False,
                    f"報告標題透露是失敗報告（「{m}」）——NotebookLM 沒真的產出內容",
                    metrics,
                )

    marker = find_failure_marker(stripped)
    # Only treat a marker as fatal when the report is also thin — a long, legit report
    # may legitimately quote the word "錯誤". A login gate is short AND has a marker.
    if marker and cjk < min_cjk:
        return CheckResult(
            False,
            f"疑似登入頁/錯誤頁（偵測到「{marker}」且中文內容過少）——多半要重登 NotebookLM",
            metrics,
        )
    if cjk < min_cjk:
        return CheckResult(
            False,
            f"中文內容過少（{cjk} 字 < 門檻 {min_cjk}）——報告可能沒真的產出",
            metrics,
        )
    if headers < min_headers:
        return CheckResult(
            False,
            f"分段 header 不足（{headers} 個 < 門檻 {min_headers}）——未達『逐段分類』要求",
            metrics,
        )
    return CheckResult(True, f"OK：{cjk} 中文字、{headers} 個 header", metrics)


def check_notion_fetch(text: str, *, min_cjk: int = 400) -> CheckResult:
    """Deterministic gate for the Notion page content fetched back via notion-fetch.

    Catches the 'page created but blank' silent failure.
    """
    stripped = (text or "").strip()
    cjk = count_cjk(stripped)
    headers = count_headers(stripped)
    metrics = {"chars": len(stripped), "cjk": cjk, "headers": headers}
    if not stripped:
        return CheckResult(False, "Notion 頁抓回來是空的", metrics)
    if cjk < min_cjk:
        return CheckResult(
            False,
            f"Notion 頁中文內容過少（{cjk} 字 < {min_cjk}）——內容可能沒寫進去",
            metrics,
        )
    return CheckResult(True, f"OK：Notion 頁有 {cjk} 中文字、{headers} 個 header", metrics)


# ---- Prompts for the fresh-context LLM evaluator (semantic layer) ----

REPORT_EVALUATOR_PROMPT = """你是品質稽核員（無寫入權限）。請只用 Read 工具讀檔，不要產生新內容。

讀取檔案：{report_path}
原始來源連結：{source_url}

請判定這份報告是否「真的成功產出」，依據：
1. 是繁體中文的網誌式報告，且明顯是針對上述來源內容（不是登入頁、錯誤訊息、或空白）。
2. 用 markdown header（##）對內容做逐段/分主題整理，不是一坨流水帳。
3. 有實質內容，不是佔位字、不是「我無法存取」這類拒答。

只輸出一行，PASS 或 FAIL 開頭，後接簡短理由。例如：
PASS：繁中、6 個分段 header、明顯對應來源影片內容。
FAIL：內容是 Google 登入頁，需重登 NotebookLM。"""

# Gate B asks the evaluator to echo the fetched page body between these markers so the
# pipeline can run a DETERMINISTIC check on the real page content — not on the verdict
# sentence. Keeps Gate B symmetric with Gate A (which reads report.md from disk).
PAGE_BODY_BEGIN = "===PAGE_BODY_BEGIN==="
PAGE_BODY_END = "===PAGE_BODY_END==="

NOTION_EVALUATOR_PROMPT = f"""你是品質稽核員（無寫入權限）。請只用 notion-fetch 把這個 Notion 頁抓回來，不要修改它。

Notion 頁面：{{page_ref}}

請依以下「兩段式」格式輸出，缺一不可：
1. 第一行：判定，**必須以 PASS 或 FAIL 開頭**（不要加粗、不要前言），後接簡短理由
   （是否非空、是否為該報告的繁中分段內容、`##` header 有無保留）。
2. 接著一行寫 `{PAGE_BODY_BEGIN}`，把你用 notion-fetch 抓回來的頁面正文「完整原樣」貼上
   （含各級標題），最後一行寫 `{PAGE_BODY_END}`。
不要捏造內容；若抓不到頁面或頁面是空的，第一行就回 FAIL，並讓兩個標記之間留空。"""


def parse_verdict(text: str) -> CheckResult:
    """Parse a PASS/FAIL verdict, tolerant of agent preamble and markdown emphasis.

    Hardened (C2): the old version only accepted PASS at the very start of line 1, so
    a lead-in (`好的\\nPASS：…`) or bold (`**PASS**`) was misread as FAIL. Now:
    - scan lines in order; the first line that *starts* with a verdict token (after
      stripping markdown emphasis) decides it — first explicit verdict wins;
    - else fall back to the first line: a lone PASS token → PASS, otherwise FAIL.
    Fail-closed: anything ambiguous or tokenless is FAIL.

    NOTE: pass only the verdict portion here (the text BEFORE the page-body markers),
    so words inside an echoed page body can't flip the verdict.
    """
    s = (text or "").strip()
    if not s:
        return CheckResult(False, "evaluator 沒有輸出任何判定", {})
    for raw in s.splitlines():
        clean = raw.strip().lstrip("*_`#> ").strip()
        up = clean.upper()
        if up.startswith("PASS"):
            return CheckResult(True, clean[:200], {})
        if up.startswith("FAIL"):
            return CheckResult(False, clean[:200], {})
    first = s.splitlines()[0]
    up0 = first.upper()
    if "PASS" in up0 and "FAIL" not in up0:
        return CheckResult(True, first[:200], {})
    return CheckResult(False, (first[:200] or "找不到明確的 PASS/FAIL 判定"), {})
