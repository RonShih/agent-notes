"""Deterministic evaluator edge cases — the boundaries test_evidence doesn't pin."""
import pytest

from agentnotes.evaluators import (
    check_notion_fetch,
    check_report_text,
    count_cjk,
    count_headers,
    find_failure_marker,
    parse_verdict,
)


def _long_report(extra: str = "") -> str:
    body = "這是一段足夠長的繁體中文內容，用來確保字數遠超過門檻。" * 15
    return (f"# 一份合格的報告{extra}\n\n{body}\n\n"
            f"## 第一段\n{'內容說明。' * 30}\n\n"
            f"## 第二段\n{'內容說明。' * 30}\n\n"
            f"## 第三段\n{'內容說明。' * 30}\n")


def test_long_report_mentioning_error_word_still_passes():
    assert check_report_text(_long_report() + "\n影片中提到一個常見的錯誤做法。").ok


def test_short_text_with_login_marker_fails():
    assert not check_report_text("請登入 Google 帳號後再試一次。").ok


@pytest.mark.parametrize("kwargs", [{"min_cjk": 100000}, {"min_headers": 99}])
def test_thresholds_fail_a_good_report(kwargs):
    assert not check_report_text(_long_report(), **kwargs).ok


def test_good_report_passes_defaults():
    assert check_report_text(_long_report()).ok


@pytest.mark.parametrize("marker", ["處理失敗", "無法產出", "未登入", "錯誤報告"])
def test_failure_title_heuristic(marker):
    t = f"# {marker}：說明\n\n{'內容。' * 300}\n## a\n內文\n## b\n內文\n## c\n內文\n"
    assert not check_report_text(t).ok


def test_count_cjk_counts_only_han():
    assert count_cjk("abc 中文 x！") == 2


def test_count_headers():
    assert count_headers("# a\n## b\nplain\n### c") == 3


def test_find_failure_marker_is_case_insensitive():
    assert find_failure_marker("Please Sign In") == "sign in"


def test_find_failure_marker_none_on_clean_text():
    assert find_failure_marker("乾淨的內容") is None


def test_notion_good_body_passes():
    assert check_notion_fetch(_long_report()).ok


def test_notion_high_threshold_fails():
    assert not check_notion_fetch(_long_report(), min_cjk=100000).ok


def test_notion_blank_fails():
    assert not check_notion_fetch("   \n ").ok


def test_parse_verdict_leading_blank_lines():
    assert parse_verdict("\n\n  PASS：可以").ok


def test_parse_verdict_none_fails_closed():
    assert not parse_verdict(None).ok
