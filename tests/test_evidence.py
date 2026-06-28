"""Offline verification of the anti-silent-failure spine.

No SDK, no network. Proves the deterministic gate PASSES a real report and FAILS
the real-world silent-failure modes, and that the contract refuses to claim
success unless a gate was actually flipped with evidence.

Run: python tests/test_evidence.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentnotes.contract import Contract  # noqa: E402
from agentnotes.evaluators import (  # noqa: E402
    check_notion_fetch,
    check_report_text,
    parse_verdict,
)

GOOD_REPORT = """# 影片重點整理：分散式系統的共識演算法

## 背景與問題
這部影片從分散式系統為什麼難講起，說明在多節點環境下，網路延遲與節點故障
讓「大家對同一件事達成一致」變得困難。作者用銀行轉帳的例子帶出一致性的重要。

## Paxos 的核心概念
接著介紹 Paxos，分成提案者與接受者兩種角色。重點在於多數決：只要超過半數
節點同意，提案就成立，因此可以容忍少數節點失效仍維持一致。

## Raft 為何更易理解
影片比較 Raft 與 Paxos，指出 Raft 把問題拆成領導者選舉、日誌複製與安全性
三塊，讓工程師更容易實作與除錯，這也是它被廣泛採用的原因。

## 領導者選舉的細節
影片進一步拆解 Raft 的領導者選舉：每個節點維護一個任期編號，當追隨者在逾時時間內
沒有收到領導者的心跳，就會自己變成候選者並發起投票。候選者向其他節點請求選票，
拿到多數票就晉升為新的領導者。任期編號確保舊領導者復活後不會造成混亂，因為它的
任期較小會被拒絕。這段用動畫示範了腦裂情況下系統如何靠多數決收斂回單一領導者。

## 日誌複製與一致性保證
領導者把每個客戶端請求當成一筆日誌條目，先寫進自己的日誌再廣播給追隨者。只有當
多數節點都確認寫入，這筆條目才會被標記為已提交並真正套用到狀態機。影片強調這個
「先複製、多數確認、才提交」的順序，是 Raft 能在故障下仍保證一致性的關鍵機制。

## 實務取捨與總結
最後談到延遲與可用性的取捨：節點越多容錯越強但寫入延遲也越高，作者建議多數應用
直接採用成熟的 Raft 實作（例如 etcd 背後的函式庫）而不要自己造輪子，並提醒一致性
不是免費的，務必依業務需求衡量強一致與高可用之間的平衡點。
"""

LOGIN_GATE = "Sign in with Google to continue.\n請登入 Google 帳號以使用 NotebookLM。"
EMPTY = "   \n  \n"
THIN = "# 標題\n太短了。"

# Real production failure: builder honestly wrote a long, well-formed Chinese failure
# report with ## headers (passes length/header checks) — the TITLE gives it away.
FAILURE_REPORT = """# NotebookLM 處理失敗報告：無法產出來源的網誌式內容

本報告如實記錄使用 NotebookLM 處理來源的嘗試過程與失敗原因，依任務要求不編造內容。
這段文字刻意寫得夠長、包含足夠的中文字數，並且有多個段落標題，用來證明就算長度與
header 數量都達標，光靠確定性長度檢查仍可能放行一份「其實是失敗」的報告，因此需要
標題啟發式與語意稽核員一起把關，才能真正擋住 silent failure 這種看似成功的情況。

## 執行過程
環境中找不到有效的登入工作階段，notebooklm doctor 顯示 Auth 為 fail，因此無法把連結
加入筆記本，也無法取得任何帶引用的研究答案，整個流程在驗證關卡就被擋下來了。

## 失敗原因
根本原因是 NotebookLM 尚未登入，且登入需要互動式瀏覽器完成 Google 驗證，無法在無頭
環境自動完成，為避免違反不得編造內容的要求，本報告不以記憶或猜測填補論文細節。
"""

failures = []


def expect(name, cond):
    status = "PASS" if cond else "FAIL"
    print(f"  [{status}] {name}")
    if not cond:
        failures.append(name)


print("== deterministic report checks ==")
expect("real report passes", check_report_text(GOOD_REPORT).ok)
expect("empty report fails", not check_report_text(EMPTY).ok)
expect("login gate fails", not check_report_text(LOGIN_GATE).ok)
expect("thin report fails", not check_report_text(THIN).ok)
expect("long failure-titled report fails (real prod case)", not check_report_text(FAILURE_REPORT).ok)
r = check_report_text(GOOD_REPORT)
expect("good report counts >=3 headers", r.metrics["headers"] >= 3)

print("== deterministic notion checks ==")
expect("real notion content passes", check_notion_fetch(GOOD_REPORT).ok)
expect("blank notion page fails", not check_notion_fetch(EMPTY).ok)

print("== verdict parsing ==")
expect("PASS line parsed true", parse_verdict("PASS：很好").ok)
expect("FAIL line parsed false", not parse_verdict("FAIL：登入頁").ok)
expect("garbage parsed false", not parse_verdict("???").ok)

print("== contract: refuses success without evidence ==")
with tempfile.TemporaryDirectory() as d:
    job = Path(d) / "job1"
    c = Contract.create(job)
    expect("fresh contract not all_pass", not c.all_pass())
    try:
        c.pass_gate("notebooklm_report", evidence="")
        expect("empty-evidence pass rejected", False)
    except ValueError:
        expect("empty-evidence pass rejected", True)
    c.pass_gate("notebooklm_report", evidence="讀了 report.md：1200 中文字、4 header")
    expect("one gate passed != all_pass", not c.all_pass())
    c.pass_gate("notion_page", evidence="notion-fetch 回讀：非空、header 在")
    expect("both gates -> all_pass", c.all_pass())
    # reload from disk to prove persistence
    c2 = Contract.load(job)
    expect("contract persists across reload", c2.all_pass())

print()
if failures:
    print(f"❌ {len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("✅ all evidence-spine checks passed")
