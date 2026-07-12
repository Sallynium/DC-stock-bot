# 模組 H：夜間策略掃描「法人鎖碼·窒息量築底」設計

日期：2026-07-12
狀態：使用者已核可設計（本檔為 brainstorming 產出）

## 背景與目標

使用者男友提供一套盤後選股策略（技術＋籌碼＋基本面三層濾網），希望每個
**開盤日 21:00** 自動掃描全市場（**上市＋上櫃**），把符合全部條件的個股
推播到訂閱頻道。純量化清單、不加 Gemini 點評（先驗證條件有效性）。

開發順序（使用者已定）：先修 4 個已知 bug → 本模組 → 晨間美股簡報（另立 spec）。

## 篩選條件（全部 AND，參數集中在 night_screener.py 頂部常數區）

| 原始條件 | 程式定義 | 參數（預設值） |
|---|---|---|
| 投信連買 ≥3 日 **或** 外資連買 ≥2 日 | 近 N 個交易日每日買超 > 0（上市 T86＋上櫃 TPEx 合併） | `TRUST_STREAK=3`、`FOREIGN_STREAK=2` |
| MACD 綠柱減少 | OSC(12,26,9) < 0 且連 2 日遞增（綠柱連兩根縮短） | `MACD_SHRINK_DAYS=2` |
| KD 低檔/中軸完成黃金交叉 | 最近 3 個交易日內發生金叉、交叉日 D ≤ 55、且最新日 K 仍 > D | `KD_CROSS_WINDOW=3`、`KD_CEILING=55` |
| 成交量小於 5 日均量（窒息量） | 今日量 < 前 5 日均量 × 比率 | `VOL_DRY_RATIO=1.0` |
| 月營收 YoY > 20% 且 MoM > 0 | 最新一個月 | `REV_YOY_MIN=20`、`REV_MOM_MIN=0` |

設計決策：KD 金叉若嚴格限定「當日」，與其他條件同日全中將幾乎恆為零檔，
故放寬為「近 3 日內完成且多方結構未破壞」；嚴格版把 `KD_CROSS_WINDOW` 調 1。

## 漏斗與數據流（21:00 排程）

```
開盤日檢查（今日 T86 有資料才跑，休市/假日靜默跳過，log 記錄）
 → TWSE T86 5 日 + TPEx 上櫃法人 5 日，逐日合併
 → 連買初篩（全市場、零 FinMind 消耗）
 → 依「投信連買天數 desc → 近 3 日投信買超張數 desc」取前 DEEP_CAP=40 檔
 → 逐檔深度驗證（asyncio.Semaphore(3)，gather return_exceptions）：
     1. 月營收 YoY/MoM（1 請求，先刷掉便宜的）
     2. 日 K 120 天 → MACD 縮柱、KD 金叉、窒息量
 → 通過者組 Embed → 推播至所有訂閱頻道；當日結果 DailyCache
```

`DEEP_CAP=40` 是 FinMind 免費額度硬約束（每檔至多 2 請求）；超過時
Embed 註明「另有 N 檔連買標的未進入深度驗證」。

## 新增元件

| 元件 | 職責 |
|---|---|
| `services/tpex.py` | 櫃買中心 OpenAPI：上櫃三大法人買賣超日報，介面比照 `twse.fetch_t86_days`（`fetch_inst_days(need, max_back)`，最新在前；非交易日空表） |
| `services/night_screener.py` | 條件常數、連買判定、漏斗執行、Embed 用結構化結果 |
| `services/indicators.py` 增量 | `macd_series(closes, fast=12, slow=26, signal=9)` → DIF/MACD/OSC（未來 /推薦 MACD 因子共用地基） |
| `cogs/night_scan.py` | 三指令 + 21:00 排程 job（bot.py 註冊，比照現有 cron） |
| `db/models.py` 增量 | `night_scan_subs` 表（channel_id BIGINT 主鍵、created_at） |

分層鐵律不變：cog 不打外部 API、services 不碰 Discord 物件。

## 指令

| 指令 | 行為 |
|---|---|
| `/夜掃訂閱` | 目前頻道加入推播清單（upsert，冪等） |
| `/夜掃退訂` | 目前頻道移出清單 |
| `/夜掃` | 立即執行（先 defer；當日已有結果直接用快取） |

## 錯誤處理

- 任一法人數據源湊不滿 5 日 → 「數據源異常」訊息；**嚴禁**包裝成「今日無標的」。
- 深度驗證逐檔檢查 FinMind 日 K 最新日＝掃描基準日，不合跳過並計數；
  **整批**被跳過 → 報數據源異常（rank_breakout 時間差事故的防呆）。
- 單檔例外只捨棄該檔（既有慣例）。
- 真零檔 → 誠實顯示，並附各關卡刷掉檔數（連買通過 X → 營收後剩 Y → 技術面後剩 Z），
  供策略作者判斷哪一關過嚴。
- 推播單一頻道失敗（頻道被刪等）不影響其他頻道。

## 測試

- `indicators.macd_series`：已知數列驗證 DIF/OSC 數值。
- 連買判定與漏斗各關卡：假 T86/TPEx frames。
- TPEx 解析器：真實 payload fixture（欄位變更時報 error log，比照 T86）。
- 訂閱 CRUD：SQLite in-memory。
- 排程註冊 smoke test；開盤日檢查（T86 空 → 跳過）。

## 範圍與限制

- 上市＋上櫃普通股；深度驗證上限 40 檔。
- 興櫃、ETF、特別股不含（沿用 get_universe 過濾）。
- 純量化，不呼叫 Gemini。

## 附帶小項：/help 功能總覽

`/help` 指令回覆一則 Embed：依模組分組列出全部指令與一行說明
（監控／日報／AI 股評／選股／排行／報價／夜掃），並註明「頻道綁定」
類指令（track_add、夜掃訂閱等）的設定方式。靜態內容集中一處，
新增模組時同步維護。無按鈕互動、無資料庫。

## 前置工作（實作計畫 Phase 0：已診斷的 4 個 bug）

1. `twse.fetch_qfiis` 補 `selectType=ALLBUT0999`（目前只回 8 檔水泥股，
   波及 /rank_ratio 與 /推薦 的市值/外資持股因子）＋ 防迴歸測試。
2. `rank._rank_breakout`：候選整批因 FinMind/TWSE 日期不一致被跳過時
   回報數據源異常（不快取），不得顯示「無標的通過」。
3. `cogs/recommend.py`：翻譯結果 filters 為空且 unsupported 非空 → 短路
   回覆「條件無法對應」，不執行全市場篩選、不呼叫決選。
4. `cogs/recommend.py`：`pick_top` 回傳 `⚠️` 開頭 → 以錯誤訊息回覆，
   不得包進結果 Embed。
