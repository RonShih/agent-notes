# agent-notes

Telegram 傳影片/論文連結 → Claude agent 用 [notebooklm-skill](https://github.com/claude-world/notebooklm-skill)
產「**繁體中文、逐段整理、用 markdown header 分類**」的網誌式報告 → 寫進 Notion → 回傳 Notion 連結。

骨架取自 [cwc-long-running-agents](https://github.com/anthropics/cwc-long-running-agents)：
**第一優先是「證據 evaluator」** —— 回報「完成」前，必須真的把產出讀回來確認有內容，
否則狀態強制停在 `passes:false` 並如實告訴你哪裡失敗，**絕不回假連結**。

## 防 silent failure 是設計核心

每個 job 都有一份 Default-FAIL 契約（`jobs/<id>/contract.json`），兩道閘門初始都是 `false`：

```
builderA(產報告) → 閘A(報告) → builderB(寫Notion) → 閘B(Notion) → 只有兩閘皆 PASS 才回「✅ 完成」
```

每道閘門跑**兩種獨立檢查、兩個都要過**：
1. **確定性本地檢查**（`evaluators.py`，無網路）：抓空白、登入頁、字數不足、分段 header 不足。
2. **fresh-context LLM 稽核員**（`agent.run_evaluator`，read-only、全新脈絡）：語意上判斷是不是
   真的對應來源的中文分段報告，而非錯誤頁或編造。

典型會被擋下的失敗：NotebookLM session 過期回空報告、Playwright 卡 login gate、Notion 頁建了卻空白。

## 行為細節

- **共用一個 NotebookLM 筆記本**：所有來源都加進名為 **「給 Agent Note」** 的同一個筆記本（不存在才建一次），
  每次提問用 `ask -s <source_id>` 把範圍鎖在這次新增的來源，避免被筆記本內其他來源汙染。筆記本名稱在
  `pipeline.py` 的 `NOTEBOOK_NAME`。
- **Notion 頁開頭自動加目錄**：每頁第一個區塊是 Notion 原生 Table of Contents block，依 `##` 標題自動產生，
  方便點擊跳轉。

## 架構

```
src/agentnotes/
  contract.py     Default-FAIL 證據契約（核心防線）
  evaluators.py   確定性檢查 + 稽核員 prompt（核心防線）
  agent.py        Agent SDK 封裝：builder（可寫/可 Notion）vs evaluator（read-only、新 context）
  pipeline.py     固定單趟 pipeline，把 evaluator 當閘
  ingest/base.py  InputAdapter 介面（Line 之後接同介面）
  ingest/telegram.py  getUpdates 長輪詢 + sendMessage
  main.py         派工迴圈
.claude/agents/evaluator.md   稽核員子代理人定義
deploy/com.ron.agentnotes.plist  launchd 常駐
tests/test_evidence.py  證據防線的離線測試（不需任何外部服務）
```

認證：靠本機已登入的 **Claude 訂閱**（2026-06-15 分池計費），**不要**設 `ANTHROPIC_API_KEY`，
Agent SDK 會走訂閱池、與終端機 Claude Code 額度分開。

## 安裝

```bash
# 1) Python 環境 + 依賴
python3 -m venv .venv
.venv/bin/python -m pip install -e .          # 或：pip install claude-agent-sdk httpx

# 2) 裝 notebooklm-skill 並登入 Google（一次性、互動）
bash scripts/install_notebooklm.sh
.venv/bin/python -m notebooklm login          # 開瀏覽器登入，session 存 ~/.notebooklm/

# 3) 設定
cp .env.example .env
#   填 TELEGRAM_BOT_TOKEN（BotFather 新開的一支 bot）
#   填 NOTION_PARENT_PAGE_ID（Notion MCP 能存取、讓 bot 在底下建資料庫的一頁）
#   NOTION_DATABASE_ID 第一次留空——首跑會自動建「NotebookLM 報告」DB，再把 id 填回 .env

# 4) Notion MCP 授權（hosted）：首次會走 OAuth；用 .venv 的 claude 在本目錄跑一次互動指令完成授權，
#    或設 NOTION_MCP_TOKEN（internal integration token）。詳見 .env.example。
```

## 驗證（由內而外，全部證據導向）

```bash
# A) 證據防線（不需任何外部服務）—— 先確認「防謊報」本身是對的
python tests/test_evidence.py
#   驗：正常報告 PASS；空白/登入頁/過短 → FAIL；契約沒證據不給過

# B) NotebookLM 段：對一支已知影片實跑，人工讀 jobs/<id>/report.md 確認繁中、逐段、## header
# C) 整鏈：把一個連結傳給 bot → 收到 ✅ + 可開的 Notion 連結
#    反向：故意讓 NotebookLM 登出 → 應收到「需重登」失敗通知，而不是假完成
```

## 跑 / 常駐

```bash
# 前景測試
PYTHONPATH=src .venv/bin/python -m agentnotes.main

# 本機常駐（launchd，非 cron）—— 編輯 plist 內絕對路徑後：
cp deploy/com.ron.agentnotes.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.ron.agentnotes.plist
tail -f logs/agentnotes.err.log
```

## 設計取捨（為何不照搬 cwc 的 `/goal` 迴圈）

cwc 的 build→evaluate→rebuild 迴圈是給「自主寫 code」用的。本 pipeline 是**固定單趟**
（NotebookLM → Notion），所以只取 cwc 的兩塊：①Default-FAIL 證據契約 + fresh-context evaluator
（最重要），②`PROGRESS.md` 續跑記錄。閘門失敗就停下通知你，不自動重試編造。

## 待辦 / 已知限制

- 入口目前只有 Telegram；Line 之後接 `ingest/base.py` 的同一介面。
- jobs 一次處理一個（避免兩個 NotebookLM/Playwright session 互撞）。
- Notion MCP 的 hosted OAuth 授權是一次性手動步驟。
