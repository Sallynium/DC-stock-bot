# 開發交接：模組 I 晨間美股/夜盤簡報

日期：2026-07-16
用途：帶去其他裝置接續開發時，貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff，接著做」即可上手。

## 一句話狀態

模組 I（晨間美股/夜盤簡報）10 個 task 中，**Task 1-3 已完成、commit 在
`feature/morning-brief` 分支上**（尚未合併回 `main`）。下一步從 **Task 4
（`services/newscatcher.py` CatchAll 非同步任務客戶端）** 開始，不是重做。

## 工作目錄與分支

- 分支：`feature/morning-brief`（尚未合併回 `main`）
- 目前 `git status` 乾淨，最新 commit：

```
539e481 feat: TXF night-session futures snapshot via Shioaji (module I)  ← 最新
bd184b7 feat: US indices + TSMC ADR snapshot via yfinance (module I)
ff4bd84 feat: DailyCache accepts custom invalidation boundary (module I)
cb26cdb docs: implementation plan for module I morning brief
11dc53b docs: morning brief (module I) design spec
5a25a37 fix: use gemini-flash-latest rolling alias, pinned 2.5 versions now 404
```

（`5a25a37` 之前是已經合併回 main 的模組 H + 兩個 production bug 修復，
與本次開發無關，僅供對照分支起點。）

## 這一輪在做什麼、為什麼

使用者男友在模組 H（夜間策略掃描）之後提出新需求：每個交易日 07:00
（開盤前）整理一份簡報，涵蓋美股收盤表現（道瓊/S&P500/那斯達克）、
台股夜盤（加權指期）、台積電 ADR、與台股相關的重大美股財經新聞，
並附一句 AI 對今日台股開盤影響的簡述。

本次會話已經**直接對三個新數據源做過真實 API 驗證**，全部確認可行：
- yfinance：美股指數 + ADR（現成路線）
- Shioaji：`api.Contracts.Futures.TXF["TXFR1"]` 讀報價完全可用，
  **不需要開通期貨交易帳戶**
- NewsCatcher CatchAll API：非同步任務制搜尋，實測 2 分鐘完成
  （文件寫最壞 10-15 分鐘），回傳品質良好（含中文摘要欄位）

**完整設計文件**：[docs/superpowers/specs/2026-07-16-morning-brief-design.md](../superpowers/specs/2026-07-16-morning-brief-design.md)
**完整實作計畫**（10 個 task，每個都有完整程式碼）：[docs/superpowers/plans/2026-07-16-morning-brief.md](../superpowers/plans/2026-07-16-morning-brief.md)

執行方式：本次會話由我（控制端）直接照 plan 文件逐 task 寫失敗測試→實作→
轉綠→commit，沒有派 subagent（跟模組 H 那次不同，屬於單一連續會話內直接
執行，效果良好，接手時延用同一節奏即可，不用特別派審查 subagent）。

## 已完成（Task 1-3，全部測試通過並 commit）

| Task | 內容 | Commit | 檔案 |
|---|---|---|---|
| 1 | `DailyCache.__init__` 增加可選 `boundary: time` 參數（預設沿用既有 15:30，晨報用 `boundary=time(0,0)` 等同「只在跨日時失效」） | `ff4bd84` | `services/dailycache.py` |
| 2 | `services/us_market.py`：美股三大指數 + 台積電 ADR，yfinance + `asyncio.to_thread` | `bd184b7` | `services/us_market.py` |
| 3 | `services/shioaji_client.py` 追加 `fetch_futures_snapshot(code="TXFR1")` | `539e481` | `services/shioaji_client.py` |

三個 task 皆已在 plan 文件的 Step 4（跑測試確認通過）驗證過，測試數：
`test_dailycache.py` 7 個、`test_us_market.py` 3 個、`test_shioaji_client.py`
10 個（含新增 3 個），全數 passed。

## 還沒開始（Task 4-10，照計畫文件逐一做）

| Task | 內容 | 備註 |
|---|---|---|
| 4 | `services/newscatcher.py`：CatchAll 非同步任務客戶端（submit/poll/pull/摘要），含 `asyncio.Lock()` 併發鎖、`config.py` 加 `NEWSCATCHER_API_KEY` | plan 文件裡有完整程式碼可直接抄；輪詢逾時設 720 秒（12 分鐘），留 Discord followup 15 分鐘上限的安全邊際 |
| 5 | `services/gemini_ai.py` 追加 `morning_brief(context)` | 比照 `analyze_theme()` 寫法，用 `GEMINI_MODEL` 非 `GEMINI_FILTER_MODEL` |
| 6 | `services/morning_brief.py`：純函式協調層，`execute()` 用 `asyncio.gather` 併行擷取三個數據源 | 四個區塊（美股/期貨/新聞/AI摘要）各自獨立降級 |
| 7 | `db/models.py` 追加 `MorningBriefSub`（完全比照 `NightScanSub`） | |
| 8 | `cogs/morning_brief.py`（`/晨報訂閱` `/晨報退訂` `/晨報` 三指令＋Embed＋06:30排程入口）＋ 順便更新 `cogs/help_info.py` 的 `/help` 清單 | 快取策略明訂「不論幾個區塊失敗都快取」（NewsCatcher 帳號同時只能跑 1 個 job） |
| 9 | `bot.py` 註冊 cog 與 06:30 排程 | |
| 10 | 更新 `docs/ARCHITECTURE.md`、全套測試、真實數據冒煙驗證、合併回 `main`、push | **push 前務必跟使用者確認**，不要自動推送 |

## 環境地雷（沿用既有，仍然有效）

- PowerShell 5.1 沒有 `&&`。
- 一律用 `.venv\Scripts\python.exe`。
- Windows 主控台 cp950：印中文腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- Shioaji 套件首次 import 偶爾會被防毒軟體暫時擋（DLL 掃描延遲），
  重跑一次通常就正常，不是真的壞掉。
- `.env` 裡已經有 `SHIOAJI_API_KEY`/`SHIOAJI_SECRET_KEY`/`GEMINI_API_KEY`/
  `NEWSCATCHER_API_KEY` 四把金鑰（這台機器上）；`.gitignore` 已排除，
  不會外洩到遠端。**NewsCatcher 帳號目前顯示 0 免費額度但實測任務仍可
  正常送出完成**（見 spec 文件範圍與限制一節）。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md) 和這份 handoff
（[docs/handoff/2026-07-16-morning-brief-handoff.md](2026-07-16-morning-brief-handoff.md)），
到 `feature/morning-brief` 分支，照
`docs/superpowers/plans/2026-07-16-morning-brief.md` 從 Task 4
（`services/newscatcher.py`）接著做。」
