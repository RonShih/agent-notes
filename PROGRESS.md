# PROGRESS

cwc-style handoff log. The bot appends one block per job so a restart can see history.

## Build status
- [x] Evidence-evaluator core: Default-FAIL contract + deterministic report/notion checks. Offline test green (`python tests/test_evidence.py`).
- [x] Agent SDK wrapper (builder/evaluator tool split). Verified against claude-agent-sdk 0.2.110; all ClaudeAgentOptions fields match.
- [x] Pipeline gate logic (builderA→gateA→builderB→gateB; success only on contract.all_pass()).
- [x] Telegram adapter + main loop. Imports + URL extraction verified.
- [x] SDK runs on SUBSCRIPTION (no ANTHROPIC_API_KEY) — smoke test returned PONG, cost tracked.
- [ ] notebooklm-skill install + Google login (manual, one-time): `bash scripts/install_notebooklm.sh` then `python -m notebooklm login`.
- [ ] Notion MCP first-run OAuth + DB auto-create (manual, one-time).
- [ ] Fill .env (TELEGRAM_BOT_TOKEN, NOTION_PARENT_PAGE_ID).
- [ ] launchd plist install (edit absolute paths first).
- [ ] End-to-end run on a real video + the silent-failure (logout) negative test.

## Job log
<!-- the bot appends: timestamp | chat | url | gate states | notion url / failure reason -->
- 2026-06-28 23:32 | 1782660251-5117498666-3 | https://www.youtube.com/watch?v=tTcxVv8HHNw | OK https://www.notion.so/38d5fc56c4398131827cc231a593c709
