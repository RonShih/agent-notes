"""Gate logic regression tests (no SDK, no network) — would have caught C1/C2.

Injects fake builder/evaluator agents into the pipeline so the gate ordering and the
success decision can be tested offline.

Run: python tests/test_gate.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentnotes import pipeline as P  # noqa: E402
from agentnotes.agent import AgentRun  # noqa: E402
from agentnotes.config import JOBS_DIR, Config  # noqa: E402
from agentnotes.evaluators import (  # noqa: E402
    PAGE_BODY_BEGIN,
    PAGE_BODY_END,
    parse_verdict,
)

# A report that passes the deterministic check (>=400 CJK, >=3 "##" headers).
GOOD_REPORT = """# 殘差學習如何讓深層網路可訓練

這份報告根據來源的帶引用整理而成，逐主題說明它要解決的問題、提出的核心方法，以及在多個
競賽上的實際表現。內容刻意寫得夠長、包含足夠的中文字數與多個分段標題，用來確認當報告本身
是合格的時候，確定性檢查與稽核員都會放行，而結構也完整到足以被獨立驗證。

## 一、它要解決的問題：越深的網路越難訓練

在這個方法出現之前，研究者已經知道增加深度能提升表現，但實務上一旦把層數疊得太高，最佳化
就會變得非常棘手，深度反而不再是助力。這篇來源正是針對這個訓練障礙，提出一套全新的框架，
讓比以往更深的網路也能被穩定地訓練出來，而不會在加深之後表現不升反降。

## 二、核心方法：把學整個函數改成學殘差

方法的精髓在於對網路層的重新表述：與其讓每一組網路層從零開始學習理想的輸出，不如讓它只學習
相對於該層輸入的殘差，也就是輸出與輸入之間的差值，再把這個差值加回原本的輸入。這個轉換看似
只是換個角度，卻從根本上降低了最佳化的難度，並讓網路能真正從增加深度當中換到準確率的提升。

## 三、實際成績：跨任務的全面領先

理論最終仍要靠成績說話，而它的表現相當有說服力：在大型影像辨識競賽上取得很低的辨識錯誤並
奪得名次，同時把這種極深的特徵表示法遷移到物件偵測、定位與影像分割等多個下游任務，全部都
拿到領先的結果，證明這套方法帶來的並非單一任務的調參優勢，而是一種能廣泛遷移的通用能力。
"""

cfg = Config(
    telegram_bot_token="x",
    telegram_allowed_chat_ids=frozenset(),
    notion_parent_page_id="",
    notion_database_id="db123",
    report_min_cjk_chars=400,
    report_min_headers=3,
)

failures = []


def expect(name, cond):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        failures.append(name)


def _install_fakes(job_id, *, notion_eval_text, gate_a="PASS：報告 OK"):
    """Patch pipeline.run_builder/run_evaluator. Builder#1 writes report.md; builder#2
    returns a Notion URL. Evaluator#1 is gate A; evaluator#2 is gate B."""
    report_path = JOBS_DIR / job_id / "report.md"
    state = {"b": 0, "e": 0}

    async def fake_builder(prompt, **kw):
        state["b"] += 1
        if state["b"] == 1:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(GOOD_REPORT, encoding="utf-8")
            return AgentRun("1500 字、3 段", None, False)
        return AgentRun("已建立頁面：https://www.notion.so/deadbeefcafe", None, False)

    async def fake_eval(prompt, **kw):
        state["e"] += 1
        return AgentRun(gate_a if state["e"] == 1 else notion_eval_text, None, False)

    P.run_builder, P.run_evaluator = fake_builder, fake_eval


def run_gate_b(job_id, notion_eval_text):
    _install_fakes(job_id, notion_eval_text=notion_eval_text)
    return asyncio.run(P.run_pipeline(job_id, "https://x.org/p", cfg))


print("== parse_verdict (C2: tolerate preamble/markdown, fail-closed) ==")
expect("plain PASS", parse_verdict("PASS：好").ok)
expect("plain FAIL", not parse_verdict("FAIL：登入頁").ok)
expect("preamble then PASS line", parse_verdict("好的，我看過了\nPASS：完整").ok)
expect("bold **PASS**", parse_verdict("**PASS**：完整").ok)
expect("inline '我判定 PASS：好'", parse_verdict("我判定 PASS：好").ok)
expect("FAIL mentioning the word PASS -> FAIL", not parse_verdict("FAIL：頁面空白，無法 PASS").ok)
expect("'not a PASS, it is a FAIL' -> FAIL", not parse_verdict("this is not a PASS, it's a FAIL").ok)
expect("garbage -> FAIL", not parse_verdict("???").ok)
expect("empty -> FAIL", not parse_verdict("").ok)

print("== Gate B (C1: deterministic check runs on real page body, no substring hatch) ==")
# The exact attack the old code let through: verdict FAIL but text contains 'PASS'.
r1 = run_gate_b("test-gateb-1", f"FAIL：頁面空白，無法 PASS\n{PAGE_BODY_BEGIN}\n{PAGE_BODY_END}")
expect("malicious FAIL-with-PASS-substring does NOT pass", not r1.ok)

# Verdict says PASS but the fetched body is empty -> deterministic check must fail it.
r2 = run_gate_b("test-gateb-2", f"PASS：看起來有寫\n{PAGE_BODY_BEGIN}\n{PAGE_BODY_END}")
expect("PASS verdict + empty body does NOT pass", not r2.ok)

# Genuine success: PASS verdict + real body echoed back.
r3 = run_gate_b(
    "test-gateb-3",
    f"PASS：分段完整保留\n{PAGE_BODY_BEGIN}\n{GOOD_REPORT}\n{PAGE_BODY_END}",
)
expect("PASS verdict + real body passes, returns notion url", r3.ok and bool(r3.notion_url))

# Missing markers entirely -> can't verify body -> fail closed even on a PASS verdict.
r4 = run_gate_b("test-gateb-4", "PASS：我覺得有寫進去（但沒有附正文）")
expect("PASS verdict but no body markers -> fail closed", not r4.ok)

print()
if failures:
    print(f"❌ {len(failures)} failed: {failures}")
    sys.exit(1)
print("✅ all gate tests passed")
