# 開發交接：夜間策略掃描（模組 H）＋ Phase 0 bug 修復 ＋ /help

日期：2026-07-15
用途：帶去其他裝置接續開發時，貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff，接著做」即可上手。

## 一句話狀態

Phase 0（4 個生產環境 bug 修復）**已全部完成、雙階段審查通過、commit 在
`feature/night-scan` 分支上**。Phase 1（模組 H 新功能）進行到 **Task 5
（MACD 指標函式）**，implementer 回報完成、commit 已在分支上，**但控制端
（我）尚未做完獨立驗證與雙審查就被中斷**——下一步從「驗證 Task 5」接著做，
不是重做。

## 工作目錄與分支

- 這不是在主目錄做的，是在 **git worktree**：`D:\ClaudeFiles\DC-stock-bot\.worktrees\night-scan`
- 分支：`feature/night-scan`（尚未合併回 `main`）
- 共用主目錄的 `.venv`（worktree 本身沒有 `.venv`，`.gitignore` 已排除）：
  跑指令一律用 `D:\ClaudeFiles\DC-stock-bot\.venv\Scripts\python.exe`
- 目前 `git status` 乾淨，最新 commit：

```
427031e feat: add MACD (DIF/signal/OSC) to indicators          ← 待驗證
fc7b13f fix: /tuijian surfaces pick_top failure as error text, not embed
b2125d8 fix: /tuijian short-circuits when every condition is unsupported
383d9d9 fix: rank_breakout reports data anomaly when candidates skipped by date mismatch
8521169 fix: MI_QFIIS missing selectType returned only 8 cement stocks
e0b1400 docs: implementation plan for module H night scan + phase-0 fixes + /help
a5b55ea docs: night-scan (module H) design spec + /help + phase-0 bug list
```

## 這一輪在做什麼、為什麼

使用者的男友提供一套盤後選股策略（法人鎖碼＋窒息量築底＋MACD/KD/營收條件），
要求：① 開盤日 21:00 全市場（**上市＋上櫃**）自動掃描並推播到訂閱頻道、
② 之後還要一份晨間美股/夜盤簡報（**尚未進入 brainstorming，只有需求，
還沒設計**）。過程中順便診斷出 4 個既有功能的生產環境 bug（見下），排在
新功能前面先修。

**完整設計文件**：[docs/superpowers/specs/2026-07-12-night-scan-design.md](../superpowers/specs/2026-07-12-night-scan-design.md)
**完整實作計畫**（14 個 task，每個都有完整程式碼）：[docs/superpowers/plans/2026-07-12-night-scan.md](../superpowers/plans/2026-07-12-night-scan.md)

執行方式：**subagent-driven-development**——每個 task 派一個乾淨的 subagent
實作，完成後再派一個 spec compliance 審查（不採信報告、獨立讀 code 驗證）、
再派一個 code quality 審查（superpowers:code-reviewer），兩關都過才算
task 完成。這套流程本身在計畫文件已經走了 5 次，很順，接手時比照辦理即可。

## 已完成並雙審通過（Task 1–5，但 5 只完成 implementer 這一關）

| Task | 內容 | Commit | 狀態 |
|---|---|---|---|
| 1 | `twse.fetch_qfiis` 補 `selectType=ALLBUT0999`（原本只回 8 檔水泥股，波及 `/rank_ratio` 與 `/推薦` 的市值/外資持股因子） | `8521169` | ✅ spec+quality 雙審通過 |
| 2 | `rank._rank_breakout` 候選過半因 FinMind/TWSE 日期不一致被跳過時回報數據源異常，不得偽裝成「零檔通過」 | `383d9d9` | ✅ spec+quality 雙審通過 |
| 3 | `/推薦` 翻譯結果全部 unsupported 時短路，不跑全市場、不燒 Gemini Pro | `b2125d8` | ✅ spec+quality 雙審通過 |
| 4 | `/推薦` 決選失敗（`⚠️` 開頭）改發錯誤文字，不得包進成功樣式 Embed | `fc7b13f` | ✅ spec+quality 雙審通過 |
| 5 | `services/indicators.py` 新增 `macd_series`（DIF/MACD/OSC），供模組 H 判斷「MACD 綠柱收斂」用 | `427031e` | ⚠️ **implementer 回報 DONE，尚未驗證** |

### Task 5 的具體待辦（下一步從這裡接）

1. 到 worktree 跑 `git log --oneline -3` 和 `git status -s` 親自核對
   commit `427031e` 確實存在、working tree 乾淨（我在中斷前已經做過這一步，
   結果正常，但仍建議接手時重跑一次確認環境沒問題）。
2. 派 **spec compliance 審查** subagent：核對 `services/indicators.py`
   新增的 `macd_series` 函式，與 `tests/services/test_indicators.py` 的
   3 個測試，是否與計畫文件 Task 5 完全一致（fast/slow/signal 預設值、
   空輸入回傳空 DataFrame 含正確欄名、手算數值驗證邏輯）。**不要採信
   implementer 的報告，要求審查 subagent 自己讀 code、自己跑測試。**
3. 派 **code quality 審查** subagent（`superpowers:code-reviewer`），
   `BASE_SHA=fc7b13fd339da84d3b64e8e5924eb48050c23994`、
   `HEAD_SHA=427031e...`（跑 `git rev-parse HEAD` 補全）。
4. 兩關都過 → 在 TaskList 標記 Task 5 完成 → 進 Task 6。

實作計畫裡 Task 5 的完整規格（含 implementer prompt 可直接複用的程式碼）
在 [2026-07-12-night-scan.md 的 Task 5 段落](../superpowers/plans/2026-07-12-night-scan.md)。

## 還沒開始（Task 6–13，照計畫文件逐一做）

| Task | 內容 | 備註 |
|---|---|---|
| 6 | `services/tpex.py`：上櫃三大法人買賣超日報客戶端 | 端點/欄位索引已在 2026-07-12 實測過，寫在計畫文件開頭「實測過的外部事實」區塊，**不用重新探測** |
| 7 | `db/models.py` 新增 `NightScanSub` 訂閱表 | |
| 8 | `services/night_screener.py` 純函式層（連買判定、營收判定、MACD/KD/量縮判定） | |
| 9 | `night_screener.execute()` 整合漏斗 | |
| 10 | `cogs/night_scan.py`（`/夜掃訂閱` `/夜掃退訂` `/夜掃` 三指令＋Embed） | |
| 11 | `bot.py` 註冊 cog 與 21:00 排程 | |
| 12 | `cogs/help_info.py`（`/help` 功能總覽） | |
| 13 | 更新 `docs/ARCHITECTURE.md`、全套測試、安全驗收（`place_order`/`StockOrder` 掃描）、合併回 `main`、push | **push 前務必跟使用者確認**，不要自動推送 |

## 過程中發現、已排入背景待辦但尚未處理的問題

Task 4 code quality 審查時發現：`cogs/screener.py`（`/filter`）和
`cogs/rank.py`（資金流向解析按鈕）也有同一種「AI 呼叫失敗時把 `⚠️` 錯誤
訊息包進成功樣式 Embed」的 bug，只是沒被 memoize、使用者重試就會恢復正常，
不算高優先。已用 spawn_task 開一張背景任務卡片（`task_b4302cc1`），
**跟這次 14-task 計畫無關，不用現在處理**，使用者之後可自行決定要不要點開。

## 環境地雷（老問題，仍然有效）

- PowerShell 5.1 沒有 `&&`。
- 一律用 `.venv\Scripts\python.exe`，PATH 上裸的 `python` 是沒裝依賴的
  D:\Python36（實為 3.13.2）。
- Windows 主控台 cp950：印中文腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- Python 3.13 連證交所要清 `VERIFY_X509_STRICT` 旗標（`services/twse.py`
  已處理，勿動）。
- FinMind 免費版不能查全市場快照（Sponsor 專屬），全市場一律走 TWSE。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md) 和這份 handoff
（[docs/handoff/2026-07-15-night-scan-handoff.md](2026-07-15-night-scan-handoff.md)），
到 `D:\ClaudeFiles\DC-stock-bot\.worktrees\night-scan`（分支 `feature/night-scan`）
先驗證 Task 5，再照 `docs/superpowers/plans/2026-07-12-night-scan.md` 用
subagent-driven-development 接著做 Task 6。」
