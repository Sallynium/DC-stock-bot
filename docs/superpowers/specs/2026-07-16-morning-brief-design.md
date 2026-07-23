# 模組 I：晨間美股/夜盤簡報設計

日期：2026-07-16
狀態：使用者已核可設計（本檔為 brainstorming 產出）

## 背景與目標

模組 H（夜間策略掃描）的設計文件裡早先提過「之後還要一份晨間美股/夜盤簡報，
尚未進入 brainstorming」。使用者男友現在把需求講具體：每個交易日 **07:00**
（開盤前）整理一份簡報，涵蓋：

1. 昨日美股收盤表現（道瓊、S&P500、那斯達克）
2. 台股夜盤（加權指期）收盤數據
3. 台積電 ADR 表現
4. 與台股相關的重大美股財經新聞
5. 簡述對今日台股開盤的影響（Gemini 一句話摘要）

本次會話已直接對三個新數據源做過真實 API 驗證，全部確認可行：

- **yfinance**：美股三大指數 + 台積電 ADR。`services/market.py` 已用同一套
  yfinance 當備援層，抓法直接沿用。
- **Shioaji 期貨報價**：`api.snapshots()` 對 `Contracts.Futures.TXF.TXFR1`
  （台指期近月連續合約）直接可用，**不需要開通期貨交易帳戶**——實測帳號
  `futopt_account` 為 `None`（沒有期貨交易戶），但純讀報價完全不受影響，
  拿到真實成交價/漲跌/量。
- **NewsCatcher CatchAll API**：非同步任務制搜尋 API。送出查詢
  （`POST /catchAll/submit`）→ 輪詢狀態（`GET /catchAll/status/{id}`，
  每 30-45 秒一次）→ 拉結果（`GET /catchAll/pull/{id}`）。官方文件寫
  10-15 分鐘，**實測單一查詢 2 分鐘完成**，回傳結構化資料含中文摘要欄位
  （`news_headline`）、事件日期、股價變動幅度、真實新聞來源連結，品質良好。

## 新增元件

| 元件 | 職責 |
|---|---|
| `services/us_market.py` | yfinance 抓道瓊/S&P500/那斯達克/台積電ADR，`asyncio.to_thread` 包裝（yfinance 為同步庫） |
| `services/newscatcher.py` | CatchAll 非同步任務封裝：送出 → 輪詢 → 拉結果 → 摘要文字化；`asyncio.Lock()` 序列化（帳號限制同時只能跑 1 個 job） |
| `services/shioaji_client.py` 增量 | `fetch_futures_snapshot(code="TXFR1")`，重用既有 `Snapshot`/`_get_api()`/`_snapshot_from()`，繞過股票專用的 `_normalize()` |
| `services/morning_brief.py` | 純函式協調層：`MorningBriefResult` dataclass、`execute()` 呼叫上述三個數據源 + Gemini 摘要，四個區塊各自獨立降級 |
| `services/gemini_ai.py` 增量 | `morning_brief(context)`，比照 `analyze_theme()` 的獨立函式寫法（非 `analyze(kind, ctx)` 三角色 dispatcher），用 `GEMINI_MODEL`（摘要非多檔比較，不需要 `GEMINI_FILTER_MODEL`） |
| `services/dailycache.py` 增量 | `DailyCache.__init__` 增加可選 `boundary: time` 參數（預設沿用現有 `time(15,30)`），晨報快取用 `boundary=time(0,0)`，等同「只在跨日時失效」 |
| `cogs/morning_brief.py` | 三指令 + 06:30 排程 job（bot.py 註冊，比照現有 cron） |
| `db/models.py` 增量 | `morning_brief_subs` 表（channel_id BIGINT 主鍵、guild_id、created_at，完全比照 `night_scan_subs`） |

分層鐵律不變：cog 不打外部 API、services 不碰 Discord 物件。

## 排程時機

**06:30**（Asia/Taipei，週一至週五），比 09:00 開盤早 2.5 小時，即使
NewsCatcher 用文件寫的最壞情況 15 分鐘處理時間，也留有充裕餘裕。整個
`run_morning_brief()` 排程入口是單一 async coroutine（送出任務→輪詢→組裝→
推播全部inline，輪詢用 `await asyncio.sleep()` 讓出事件迴圈，不阻塞其他
bot 功能），不拆成兩個獨立排程 job，避免跨 job 傳遞狀態的額外複雜度。

## 指令

| 指令 | 行為 |
|---|---|
| `/晨報訂閱` | 目前頻道加入推播清單（upsert，冪等） |
| `/晨報退訂` | 目前頻道移出清單 |
| `/晨報` | 立即執行（先 defer；當日已有結果直接用快取） |

## 錯誤處理與降級策略

- **四個區塊各自獨立降級**：美股指數、台指期夜盤、財經新聞、Gemini 摘要，
  任一數據源失敗只在該區塊顯示 `⚠️ 該項數據暫時無法取得`，不拖垮整份簡報
  ——沿用「數據源故障 ≠ 沒有標的通過」的誠實原則，但這次是「單一區塊故障
  ≠ 整份簡報失敗」的區塊化版本。
- **快取策略明訂為「無論幾個區塊失敗都快取」**：不同於 `night_scan._scan()`
  「只在全部成功時才快取」，晨報的 NewsCatcher 呼叫有帳號級 job 併發限制
  （同時只能跑 1 個），若因為快取策略太嚴格導致同一天內反覆重試，會不斷
  搶佔僅有的 job 額度。取捨後決定：不論本次執行幾個區塊降級，結果照樣寫入
  快取，避免當日重複觸發 NewsCatcher。
- **NewsCatcher 併發鎖**：06:30 排程與使用者手動 `/晨報`（快取未命中時）
  有機會撞在一起搶帳號僅有的 1 個 job 名額。`newscatcher.py` 內建模組級
  `asyncio.Lock()` 單例（比照 `shioaji_client.py` 的既有模式），序列化存取。
- **輪詢逾時上限 720 秒（12 分鐘）**：`/晨報` 手動觸發、快取未命中時，
  NewsCatcher 最壞情況 15 分鐘＋其餘三個數據源＋Gemini 呼叫加總，會逼近
  Discord followup webhook token 的 15 分鐘有效期上限。輪詢逾時就讓新聞
  區塊顯示降級文字，不繼續等，留安全邊際。
- 推播單一頻道失敗（頻道被刪等）不影響其他頻道（沿用 `night_scan.py` 慣例）。

## 測試

- `DailyCache` 自訂 `boundary` 參數：確認 `time(0,0)` 等同「只在跨日時失效」，
  預設行為（既有呼叫端）不變。
- `us_market.fetch_us_snapshot`：mock yfinance，涵蓋全成功/部分失敗/全失敗。
- `shioaji_client.fetch_futures_snapshot`：比照既有股票 snapshot 測試模式。
- `newscatcher`：mock 三步驟 HTTP 呼叫，涵蓋逾時、沒金鑰、成功摘要三種情境。
- `morning_brief.execute()`：monkeypatch 三個數據源 + Gemini 摘要，驗證四區塊
  獨立降級不互相拖累。
- `cogs/morning_brief.py`：指令中文名稱斷言、Embed 全成功/部分失敗/全失敗
  三種情境（比照 `test_night_scan_cog.py`）。
- `MorningBriefSub` CRUD：SQLite in-memory（比照 `NightScanSub`）。

## 範圍與限制

- 財經新聞查詢範圍鎖定「台積電 ADR／美股大盤／半導體類股」相關，不做
  漫無邊際的「全球財經新聞」搜尋（NewsCatcher 的 `/validate` 端點本身也
  建議查詢要聚焦單一事件類型，查詢過廣會被標記 `too_vague`）。
- 台指期夜盤僅讀近月連續合約（`TXFR1`）報價，不涉及任何下單路徑
  （沿用模組 A 的零下單鐵律）。
- NewsCatcher CatchAll 帳號目前 `monthly_free_credits: 0`，但實測任務仍可
  正常送出與完成；若日後帳號額度真的被鎖住，`fetch_morning_news` 會依既有
  慣例回傳 `""`，該區塊顯示降級文字，不影響其餘三個區塊。
