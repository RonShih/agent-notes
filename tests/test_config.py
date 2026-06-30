"""Config + .env parsing."""
import os

from agentnotes.config import Config, _load_dotenv


def test_load_dotenv_parses_and_never_overrides(tmp_path, monkeypatch):
    for k in ("AN_A", "AN_B", "AN_C", "AN_KEEP"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AN_KEEP", "keep-me")  # pre-existing var must NOT be overridden
    p = tmp_path / ".env"
    p.write_text(
        "# a comment line\n"
        "\n"
        "AN_A=hello\n"
        'AN_B="quoted value"\n'
        "AN_C='single quoted'\n"
        "JUST_A_LINE_NO_EQUALS\n"
        "AN_KEEP=should-not-win\n",
        encoding="utf-8",
    )
    _load_dotenv(p)
    assert os.environ["AN_A"] == "hello"
    assert os.environ["AN_B"] == "quoted value"
    assert os.environ["AN_C"] == "single quoted"
    assert "JUST_A_LINE_NO_EQUALS" not in os.environ
    assert os.environ["AN_KEEP"] == "keep-me"


def test_load_dotenv_missing_file_is_noop(tmp_path):
    _load_dotenv(tmp_path / "nope.env")  # must not raise


def test_config_allowlist_parsing(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "123, -456 , notanint, 78.9, 789, ")
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", "pp")
    monkeypatch.setenv("REPORT_MIN_CJK_CHARS", "250")
    monkeypatch.setenv("REPORT_MIN_HEADERS", "5")
    cfg = Config.load()
    assert cfg.telegram_bot_token == "tok"
    assert cfg.telegram_allowed_chat_ids == frozenset({123, -456, 789})
    assert cfg.notion_parent_page_id == "pp"
    assert cfg.report_min_cjk_chars == 250
    assert cfg.report_min_headers == 5


def test_config_empty_allowlist_is_open(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "")
    assert Config.load().telegram_allowed_chat_ids == frozenset()
