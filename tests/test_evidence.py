"""The anti-silent-failure spine: deterministic gate + Default-FAIL contract."""
import pytest

from agentnotes.contract import Contract
from agentnotes.evaluators import check_notion_fetch, check_report_text, parse_verdict

LOGIN_GATE = "Sign in with Google to continue.\n請登入 Google 帳號以使用 NotebookLM。"
EMPTY = "   \n  \n"
THIN = "# 標題\n太短了。"

# Real production failure: a long, well-formed Chinese failure report with ## headers —
# passes length/header checks; the TITLE is what gives it away.
FAILURE_REPORT = (
    "# NotebookLM 處理失敗報告：無法產出來源的網誌式內容\n\n"
    + ("本報告如實記錄處理來源失敗的原因，依任務要求不編造內容，刻意寫得夠長以證明"
       "光靠長度檢查仍可能放行一份其實是失敗的報告。" * 6)
    + "\n\n## 執行過程\n環境中找不到有效登入工作階段，notebooklm doctor 顯示 Auth 為 fail。\n"
    + "\n## 失敗原因\n根本原因是 NotebookLM 尚未登入，需互動式瀏覽器完成 Google 驗證。\n"
)


def test_good_report_passes(good_report):
    assert check_report_text(good_report).ok


def test_empty_report_fails():
    assert not check_report_text(EMPTY).ok


def test_login_gate_fails():
    assert not check_report_text(LOGIN_GATE).ok


def test_thin_report_fails():
    assert not check_report_text(THIN).ok


def test_long_failure_titled_report_fails():
    assert not check_report_text(FAILURE_REPORT).ok


def test_good_report_has_enough_headers(good_report):
    assert check_report_text(good_report).metrics["headers"] >= 3


def test_notion_real_content_passes(good_report):
    assert check_notion_fetch(good_report).ok


def test_notion_blank_fails():
    assert not check_notion_fetch(EMPTY).ok


@pytest.mark.parametrize("text, ok", [
    ("PASS：很好", True), ("FAIL：登入頁", False), ("???", False),
])
def test_parse_verdict_basics(text, ok):
    assert parse_verdict(text).ok is ok


def test_contract_refuses_success_without_evidence(tmp_path):
    job = tmp_path / "job1"
    c = Contract.create(job)
    assert not c.all_pass()
    with pytest.raises(ValueError):
        c.pass_gate("notebooklm_report", evidence="")
    c.pass_gate("notebooklm_report", evidence="讀了 report.md：1200 中文字、4 header")
    assert not c.all_pass()  # one gate is not enough
    c.pass_gate("notion_page", evidence="notion-fetch 回讀：非空、header 在")
    assert c.all_pass()
    assert Contract.load(job).all_pass()  # persists across reload
