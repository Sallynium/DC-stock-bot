# StockMaster Bot 架構說明書

最後更新：2026-08-26（涵蓋模組 A–I；含全專案效能優化見
`docs/handoff/2026-07-19-optimization-handoff.md`、生產環境事故修復見第 11 節、
資料庫持久化事故見第 8 節、模組 H 夜掃改版見第 12 節）

> 給接手開發者/AI：這份是全局地圖。動工前先讀這份 + 最新的
> `docs/handoff/`，個別功能的設計決策見 `docs/superpowers/specs/`。

## 1. 系統總覽

```
Discord 使用者
   │  Slash Commands / Buttons
   ▼
bot.py ──── APScheduler (Asia/Taipei cron)
   │              ├─ 盤中掃描 09:00-13:30 每5分 → cogs/alerts
   │              └─ 盤後日報 15:30            → cogs/daily_report
   ▼
cogs/ (指令層：互動、Embed、defer/followup)
   ▼
services/ (引擎層：數據抓取、量化計算、AI prompt)
   ▼
四個外部數據源 + Gemini + PostgreSQL/SQLite
```

分層鐵律：**cogs 不直接打外部 API、services 不碰 Discord 物件**；
數值計算（indicators.py）與數據取得完全分離。

## 2. 功能模組

| 模組 | 指令/觸發 | cog | service | 說明 |
|---|---|---|---|---|
| A 盤中監控 | `/alert_*`；排程每 5 分 | alerts.py | market, indicators | 觸價/KD交叉/跌破均線，批量 Shioaji snapshot 抓價 |
| B 盤後日報 | `/track_*` `/report_now`；排程 15:30 | daily_report.py | finmind, context_builder | 法人籌碼 Embed 日報 |
| C AI 股評 | `/why` `/revenue` `/sentiment` + 日報按鈕 | ai_analysis.py | gemini_ai, context_builder | 三大角色單股分析；DynamicItem 持久按鈕 |
| D 互動 UI | 附掛於日報/排行訊息 | (跨 cog) | — | 重啟後仍可響應 (custom_id 正則路由) |
| E 智能選股 | `/filter <三種策略>` | screener.py | screener, gemini_ai | 固定策略：全市場初篩 → Gemini 決選 3 檔 |
| F 籌碼排行 | `/rank_join` `/rank_ratio` `/rank_breakout` | rank.py | rank, gemini_ai | Top 10 排行 + 資金流向題材按鈕 |
| — 即時報價 | `/quote` | quote.py | shioaji_client, market | 交易所級報價，yfinance 備援 |
| G 自然語言選股 | `/推薦 條件:<白話> 檔數:<1-10>` | recommend.py | nl_screener, gemini_ai | 白話 → 因子 DSL → 篩選 → 決選 N 檔 |
| H 夜間策略掃描 | `/夜掃*`；排程開盤日 21:00 | night_scan.py | night_screener, tpex, twse, finmind | 小資族法人潛伏：護欄排除＋100 分評分排名，上市+上櫃，頻道訂閱推播（改版緣由見第 12 節） |
| I 晨間簡報 | `/晨報*`；排程開盤日 06:30 | morning_brief.py | morning_brief, us_market, shioaji_client, marketaux, gemini_ai | 美股收盤+台指期夜盤+ADR+財經新聞+AI開盤展望，四區塊獨立降級 |
| — 功能總覽 | `/help` | help_info.py | — | 靜態指令清單，標注頻道綁定 |

## 3. 數據源分工（為什麼有四個源）

| 數據源 | 用途 | 關鍵限制 |
|---|---|---|
| **TWSE** (`services/twse.py`) | 全市場單日快照：收盤行情 (STOCK_DAY_ALL)、估值 (BWIBBU_ALL)、法人日報 (T86)、外資持股 (MI_QFIIS) | 僅上市；OpenAPI 只有最新日、rwd 接口可帶歷史日期；**Python 3.13 需清 `VERIFY_X509_STRICT` 旗標**（憑證缺 SKI，twse.py 已處理勿動） |
| **FinMind** (`services/finmind.py`) | 個股級深度數據：歷史日 K、財報 EPS、月營收、股利、新聞、股票池 (TaiwanStockInfo) | **免費版不能全市場快照**（不帶 data_id 回 400，Sponsor 專屬；TaiwanStockInfo 例外）；429/402 指數退避 |
| **Shioaji** (`services/shioaji_client.py`) | 即時報價 snapshot（批量）、當日 1 分 K（重採樣 5 分）、期貨 snapshot（`fetch_futures_snapshot`，不需期貨戶） | 同步庫全部 `asyncio.to_thread`；登入單例；**`simulation=True` 固定預設**（金鑰有交易權限，此為安全帶）；**全 codebase 零下單路徑**；**套件版本鎖死 `shioaji==1.5.6`**（`>=1.2` 曾讓本機與 Zeabur 解析到不同版本，`login()` 參數不相容，見第 11 節）；`snapshot.ts` 奈秒數已是台灣當地時間，勿再套 `tz=Taipei` 二次轉換（`_snapshot_from` 已處理，同見第 11 節） |
| **yfinance** (`services/market.py` 備援層) | Shioaji 故障/未設金鑰時的行情 fallback；日 K 歷史 | 有延遲、偶發抓不到 |
| **TPEx** (`services/tpex.py`) | 上櫃三大法人買賣超日報＋上櫃全市場收盤行情（模組 H） | www 接口帶西元日期可查歷史日；fields 名稱重複、解析用固定索引（row[10]=外資合計、row[13]=投信）；非交易日 stat=ok 但 data 空。行情走 `openapi/v1/tpex_mainboard_daily_close_quotes`，**不支援日期參數**（永遠回最新日，同 TWSE STOCK_DAY_ALL） |
| **yfinance 美股** (`services/us_market.py`) | 美股三大指數＋台積電 ADR 收盤快照（模組 I） | 同步庫走 `asyncio.to_thread`；單一標的失敗只跳過該檔 |
| **Marketaux** (`services/marketaux.py`) | 財經新聞搜尋＋情緒分數（模組 I，取代 NewsCatcher，見第 11 節） | 同步 REST API（`GET /v1/news/all`，即時回應，非任務制）；按 `symbols`（如 `TSM`）查詢，回傳含 `entities[].sentiment_score`；免費方案 100 次/日，晨報一天只用 1 次；未設金鑰回空值降級 |

`services/market.py` 是行情雙源 facade：**Shioaji 優先 → yfinance 備援**，
對外函式簽名固定（`fetch_latest_prices` 批量 / `fetch_latest_price` /
`fetch_intraday_5m` / `fetch_daily_history`），cogs 無感切換。

**全市場掃描類功能（E/F/G）的標準路線**：TWSE 快照刷掉 95% →
FinMind 個股級精篩（上限 25-30 檔，`asyncio.Semaphore(3)` 併發閘門）。

## 4. Gemini 引擎 (`services/gemini_ai.py`)

| 入口 | 模型 | 用途 |
|---|---|---|
| `analyze(kind, ctx)` | flash | 模組 C 三角色單股分析（含空值安全閥防幻覺） |
| `analyze_theme(ctx)` | flash | 模組 F 排行榜題材歸納 |
| `pick_top(ctx, n)` / `pick_three(ctx)` | flash (`GEMINI_FILTER_MODEL`，預設 flash；pro 免費配額為 0，需開通 Billing 才可指回) | 模組 E/G 基金經理人決選（多檔橫向比較，推理重） |
| `translate_screen_query(text)` | flash | 模組 G 白話 → DSL（structured output，temperature 0） |

**模型名稱用滾動別名，不釘死版本號**：`GEMINI_MODEL`/`GEMINI_FILTER_MODEL`
預設 `gemini-flash-latest`（2026-07-16 實測：`gemini-2.5-flash`／
`-flash-lite` 皆已對新金鑰回 404「不再提供」，`gemini-2.5-pro` 免費配額
回 429；用 `-latest` 別名讓 Google 換代時自動跟著換，不用再犯一次）。

防幻覺三道防線：① Context 只給結構化真實數據；② prompt 明令「嚴禁清單外股票/虛構數據」；
③ 模組 G 的 `response_schema` 因子名 enum 鎖死白名單，翻不出的條件只能進 `unsupported`。
失敗訊息一律 `⚠️` 開頭 → 呼叫端以此判斷「不快取、可重試」。

翻譯層有 few-shot 範例 + 每次記 log（`原文 → DSL`），翻歪的句子從 log 撈出來
加進範例即可迭代品質。

## 5. 模組 G：/推薦 三段式（2026-07-10 新增）

```
白話條件 ─① Gemini 翻譯(schema 鎖白名單)→ DSL
        ─② nl_screener.parse_query 驗證 → execute()
             lazy 抓需要的快照 → 向量化過濾 → 排序
             深度因子(均線/量比/營收YoY/EPS)僅驗證初篩前 30 檔
             候選前 15 檔 + facts(條件因子值 + 固定基本盤:法人/估值)
        ─③ gemini_ai.pick_top(ctx, N) → Embed
             (含 AI 條件解讀 interpretation，供使用者驗證翻譯)
```

- `FACTORS` registry（nl_screener.py）是**單一事實來源**：schema enum、
  因子選單、欄位計算全由此生成；有測試防兩處漂移。
- 19 因子：快照層 15（價量/估值/法人 1-5 日/持股比/市值/產業）+ 深度層 4。
- enrichment 軟失敗：條件沒用到的法人/估值基本盤抓不到只略過，不害整筆查詢。
- NL 條件每次不同 → 結果不快取（底層快照有 DailyCache 頂著）。

## 6. 快取策略

| 快取 | 位置 | 失效邏輯 |
|---|---|---|
| 全市場快照 (day_all/per) | twse.py `_snapshot_cache` | `DailyCache`：**15:30 盤後發布線**（盤前抓的快照在 15:30 後自動失效重抓） |
| 排行/選股結果 | rank.py、cogs/screener.py | 同上；數據源故障（data_date 空）不快取 |
| 股票池 universe | twse.py | 當日 |
| 個股名稱 | finmind.py `_name_cache` | 進程生命週期 |
| Shioaji 登入 | shioaji_client.py `_api` 單例 | 呼叫失敗 `_reset()` → 下次自動重登 |
| 夜掃結果 | night_scan.py `NightScanCog._cache` | `DailyCache` 同 15:30 線；數據源異常（data_date 空）不快取 |
| 晨報結果 | morning_brief.py `MorningBriefCog._cache` | `DailyCache(boundary=time(0,0))` 只在跨日失效；**不論部分區塊降級皆快取**（避免同一天內反覆重打三個外部數據源） |

## 7. 錯誤處理慣例

- **數據源故障 ≠ 沒有標的通過**：`data_date == ""` 代表故障，必須顯示
  「數據源異常」而非「今日無標的」——把故障包裝成紀律性空手會誤導交易決策。
- 個股級批量檢查一律 `gather(return_exceptions=True)`：單檔失敗捨棄該檔，不拖垮整批。
- cog 載入與 app command 有全域錯誤隔離（bot.py）。
- 對外 API 全部帶指數退避；FinMind 4xx（402/429 除外）不重試；
  **最後一次重試失敗後不再退避 sleep**（沒有下一次了，多睡只是拖慢失敗回報）。
- **HTTP 層共用 session**：twse.py 與 finmind.py 各持一個模組級
  `aiohttp.ClientSession` 單例（lazy 建立、`bot.close()` 時釋放），
  不要改回每請求新建 session——連線池與 TLS 握手成本差很多。
  測試 mock `ClientSession` 時記得比照 test_finmind.py 用 autouse fixture
  重置 `_session` 單例。

## 8. 資料庫與排程

- SQLAlchemy async；`DATABASE_URL` 未設時 fallback SQLite（本地開發零設定）。
- 表：`users_config`、`tracked_tickers`（日報追蹤）、`alert_rules`（監控規則，UUID 主鍵）、
  `night_scan_subs`（夜掃頻道訂閱）、`morning_brief_subs`（晨報頻道訂閱）。
- APScheduler（`config.TAIPEI_TZ`）：盤中掃描 cron、13:35 觸發標記重設、15:30 日報、21:00 夜掃、
  06:30 晨報；`on_ready` 有排程器自我修復檢查。
- **⚠️ 生產環境部署前必須確認 `DATABASE_URL` 真的指向 Postgres**（2026-07-23
  事故：Zeabur 上這個環境變數從未設定，bot 一直悄悄跑在 SQLite fallback，
  資料庫檔案活在容器暫存磁碟；容器重啟/重新部署一次，`night_scan_subs`
  等表就無聲歸零——訂閱前一天還正常推播，隔天顯示「無訂閱頻道」且無任何
  錯誤訊息）。驗證方式：看 bot 啟動 log 那行「資料庫初始化完成 (...)」，
  括號內容是 `sqlite+aiosqlite:///stockbot.db` 就是沒接對；應為
  `host:port/database` 格式。詳見 `.env.example` 的 `DATABASE_URL` 註解。

## 9. 安全鐵則

1. **零下單**：全 codebase 禁 `place_order`/`StockOrder`
   （唯一例外 `scripts/shioaji_cert_test.py`）。驗收指令：
   `Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"` 應無實碼命中。
2. Shioaji `simulation=True` 預設不准改；金鑰只放 `.env`（已 gitignore）。
3. 所有 AI 產出附「非投資建議」免責 footer。

## 10. 測試與開發環境

- pytest（asyncio auto 模式，見 pytest.ini），目前 **148 個測試**；
  執行：`.venv\Scripts\python.exe -m pytest -q`。
- 依賴分兩份：`requirements.txt`（production image 用）與
  `requirements-dev.txt`（含 pytest，本地開發裝這份）。
- `.dockerignore` 已排除 `.venv`/`.git`/`tests`/`docs` 等，
  勿刪——`COPY . .` 沒有它會把數百 MB 塞進 image。
- **一律用 `.venv\Scripts\python.exe`**：PATH 上裸的 `python`（D:\Python36，
  實為 3.13.2）沒裝依賴。
- Windows 主控台 cp950：印中文的腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- PowerShell 5.1 沒有 `&&`。
- 測試慣例：monkeypatch + AsyncMock；模組級快取/單例用 autouse fixture 重置。
- 部署：Railway（Dockerfile 自動偵測，見 `railway.json`），環境變數見 `.env.example`。
  原部署在 Zeabur，2026-11 Zeabur 服務終止後搬遷至 Railway；下方第 11 節
  列出的生產事故教訓（多數在 Zeabur 上發生）仍有效，搬遷不代表這些坑消失。
- Windows 本機開發：防毒軟體/應用程式控制原則有時會擋原生套件**首次**
  import（numpy、shioaji 都踩過，錯誤訊息像 `DLL load failed` 或「應用
  程式控制原則已封鎖此檔案」）。多半是掃描延遲，重跑一次通常就正常；
  真的一直失敗才需要排查套件安裝本身。

## 11. 生產環境踩過的坑（依時間序，供未來排查對照）

同一種錯誤徵狀日後很可能再出現在不同功能上，先查這裡再重新從頭排查。

- **2026-07-16｜Gemini 模型下架**：`gemini-2.5-flash`/`-flash-lite` 對新
  申請的 API 金鑰回 404「不再提供」，`gemini-2.5-pro` 免費配額則是 429。
  改用 Google 維護的滾動別名 `gemini-flash-latest`（見第 4 節）。
  **教訓：模型名稱一律用滾動別名，不要釘死版本號**，否則版本下架時
  整支功能會無預警全滅。
- **2026-07-16｜Shioaji 時間戳多轉一次時區**：`snapshot.ts` 奈秒數本身
  就已經是台灣當地時間的數字，用 `datetime.fromtimestamp(ts, tz=Taipei)`
  會被當成真正的 UTC epoch 又轉一次，多加 8 小時（Discord 上顯示「今天
  晚上」而非實際的「上午」）。已在 `_snapshot_from` 修正：先以 UTC 解出
  原始數字組成、再直接標記時區，不做二次位移。**教訓：外部 API 回傳的
  時間戳型別是 epoch 不代表語意就是 UTC，要拿真實時鐘核對，不能只看
  型別假設**。
- **2026-07-17｜Shioaji 套件版本漂移**：`requirements.txt` 原本寫
  `shioaji>=1.2`（無上限），本機與 Zeabur 各自 `pip install` 的時間點
  不同，解析到不同版本；Zeabur 上的版本較舊、`Shioaji.login()` 不支援
  `contracts_timeout` 參數，整批報價因 `TypeError` 全面 fallback
  yfinance（Shioaji 完全沒真正連線成功，錯誤只安靜寫進 log）。已改鎖死
  `shioaji==1.5.6`（本機實測過的確切版本）。**教訓：行為會隨版本浮動、
  且沒有型別檢查、只在執行期才會炸的第三方套件，一律鎖確切版本號，
  不要用 `>=`**。
- **2026-07-17｜NewsCatcher 403（Cloudflare 擋 bot UA）→ 換 UA 後仍 403**：
  `services/newscatcher.py` 原本沿用 codebase 一貫「誠實表明是機器人」
  的 User-Agent（比照 `twse.py` 的 `StockMasterBot/1.0 (...)` 慣例），
  被 NewsCatcher CatchAll 前面的 Cloudflare 擋掉回 403；改成瀏覽器樣式
  UA 後，**本機重測完全正常（同一支未改過的程式碼可重複成功送出任務），
  但 Zeabur 部署後仍然 403**。同一個 commit、同一組 header，本機過得去、
  Zeabur 過不去，代表問題根源**不是 UA 內容**，而是 Zeabur 的雲端主機
  IP 被 Cloudflare 的機器人信譽評分擋下（資料中心 IP 段常見於此類封鎖，
  跟 header 怎麼寫無關）。已把 `submit_job`/`_get_status`/`fetch_results`
  的錯誤處理從 `raise_for_status()`（會吞掉回應內容）改成手動檢查狀態碼
  ＋記錄完整回應內容，往後遇到類似情況至少能看到對方實際回了什麼
  （而非只有一行 `403 Forbidden`）。**最終解法：整個換掉新聞來源**——
  改用 Marketaux（`services/marketaux.py`，同步 REST API、免費 100
  次/日、無需信用卡），同樣的呼叫方式（含誠實 bot UA，完全沒改成瀏覽器
  樣式），`services/newscatcher.py` 與其測試已刪除。2026-07-21 已在 Zeabur
  正式排程跑出真實新聞內容，**確認 Zeabur 上完全正常，問題徹底解決**。
  **教訓：當一個外部服務的網路層問題卡在對方的資安機制上、自己完全
  無法控制時（IP 信譽、Cloudflare 規則），與其花時間繞過，不如優先評估
  「換一個做同件事、但架構更簡單/更不容易被擋的服務」——本例中 Marketaux
  的同步 REST 設計從根本上避開了整個問題，而不是治標**。
- **2026-07-21｜晨報 Embed 欄位超過 Discord 1024 字元上限，整則推播失效**：
  Marketaux 換上後新聞抓得到了，但 `build_news_summary` 一次組 5 則新聞
  （含標題+描述+情緒分數）疊起來常常超過 Discord 單一 Embed 欄位 1024
  字元上限；一旦超過，`channel.send()` 直接被 Discord 判 400 拒絕，
  **整則訊息完全沒送出**，但 APScheduler 日誌仍顯示 `run_morning_brief`
  「executed successfully」（因為排程本身有跑，例外是被 cog 內的
  per-channel try/except 接住並記錄，只是使用者端什麼都沒收到）。
  改用 `embed.description`（上限 4096，比單一 field 的 1024 寬裕很多）
  組合四個區塊，用 Markdown 粗體（`**📈 美股收盤**`）當段落標題，取代原本
  四個 `add_field`；仍保留 `_clamp()` 防呆裁切到 4096 以內。
  `services/morning_brief.py` 組給 Gemini 看的 context 維持完整長度不受
  影響（裁切只發生在顯示層，不影響 AI 摘要品質）。
  **教訓：排程 job「執行成功」不代表使用者真的收到東西**——中間任何一步
  被 try/except 接住的例外都會讓日誌看起來正常、但實際上沒有对外效果；
  Discord Embed 單一欄位（`add_field`）上限只有 1024 字元，遠比
  `description`（4096）緊，**組合多段外部拼接文字時優先用 description
  而非拆多個 field**，且無論用哪種都要主動裁切，不能假設內容一定夠短**。
- **2026-08-04｜Gemini 503 UNAVAILABLE（暫時性流量尖峰）沒有重試，晨報
  AI 摘要區塊整個降級**：`services/gemini_ai.py` 的 `_generate()` 與
  `translate_screen_query()` 原本都是單試一次，任何例外（含 Google 自己
  標註「temporary，please try again later」的 503）直接放棄回傳 `⚠️`。
  已補上指數退避重試（`GEMINI_MAX_RETRIES=3`、`GEMINI_BASE_BACKOFF_SECONDS=2.0`），
  規則沿用專案既有慣例（「FinMind 4xx（429 除外）不重試」同一套邏輯）：
  5xx 一律視為暫時性重試，4xx 只有 429（配額/流量突發限流）重試，其餘
  4xx（如模型名稱打錯）重試也沒用、直接放棄。**教訓：`services/gemini_ai.py`
  是全 codebase 唯一沒有套用「對外 API 全部帶指數退避」慣例的外部服務
  客戶端**（`twse.py`/`newscatcher.py` 當初都有，Gemini 因為是 SDK 呼叫
  而非手刻 HTTP 請求，容易被忽略同一條慣例也適用）——新增外部服務時，
  不管是手刻 aiohttp 還是官方 SDK，都要問一次「暫時性錯誤要不要重試」。
- **2026-08-06｜Shioaji session token 過期，晨報台指期夜盤區塊降級**：
  `fetch_futures_snapshot` 在晨報 06:30 排程失敗，log 只寫「重置連線」，
  一開始**誤判**成夜盤（15:00–05:00）已收盤、日盤（08:45）未開盤的
  06:30 空窗期問題——這個假設錯了，實際 traceback 是
  `shioaji.TokenError: StatusCode: 401, Detail: Token is expired`。
  真正根因：`_api` 是模組級單例，登入一次後永久快取，只有呼叫失敗時
  才 `_reset()`（下次呼叫才重新登入）；晨報 06:30 是當日第一次呼叫
  Shioaji，距離上次登入太久，session token 在伺服器端過期。`/quote`、
  盤中掃描（每 5 分）等高頻呼叫端遇到同樣情況很快會自然重試，但晨報
  一天只跑一次，失敗了要等隔天才自動復原。已在 `fetch_futures_snapshot`
  加「失敗就重置並立即重試一次」，只加在這個函式（其餘 `snapshots()`/
  `kbars_5m()` 呼叫頻率高、失敗成本低，維持原本「留給下次呼叫重試」的
  設計，沒有一併加重試）。**教訓：① 對日誌訊息的猜測要用 traceback
  驗證，不能只憑「發生時間點看起來像什麼」就下結論**（一開始的夜盤
  空窗期假設看似合理，實際上完全不是同一回事）；**② 重試要不要加，
  取決於「這個呼叫端多快會有下一次自然重試機會」，不是每個外部服務
  呼叫都要無腦加重試**——一天一次的排程跟每 5 分鐘一次的排程，同一種
  失敗的實際代價差很多。
- **2026-08-26｜Gemini `generate_content` 沒有逾時，掛住不回應導致
  Discord webhook token 過期，使用者什麼都收不到**：`/rank_*` 排行榜的
  「🤖 Gemini 資金流向解析」按鈕，實測單次呼叫從發出到最終報錯掛了
  **15 分鐘**（`AFC is enabled` 記到下一個重試警告之間隔了 11 分鐘，
  第二次重試又掛了近 4 分鐘）；503 UNAVAILABLE 這次不是像 08-04 那次
  快速回應，而是請求整個懸著不回應。既有的指數退避重試邏輯本身沒問題，
  但因為每次嘗試沒有逾時上限，重試迴圈的總耗時可以無上限累加——而
  Discord 的 interaction webhook token 從互動建立起**固定 15 分鐘後失效**
  （平台硬限制，非我方可調），一旦重試迴圈拖過這個視窗，
  `interaction.followup.send()` 最終才發現 token 已過期，丟出
  `discord.errors.HTTPException: 401 Unauthorized (error code: 50027):
  Invalid Webhook Token`，被 `discord.ui.view` 的例外處理吞掉只寫進
  log（`Ignoring exception in view ...`），使用者端的按鈕永遠停在
  「思考中」、什麼訊息都不會出現。已在 `services/gemini_ai.py` 用
  `asyncio.wait_for(..., timeout=GEMINI_TIMEOUT_SECONDS)`（60 秒）包住
  `generate_content` 呼叫，逾時視為暫時性錯誤、走既有退避重試同一條路；
  最差情況（3 次嘗試皆逾時 + 2 次退避）壓在約 3 分鐘內，對 15 分鐘視窗
  留足安全邊際。`_generate()`（`analyze`/`pick_top`/`analyze_theme`/
  `morning_brief` 共用）與 `translate_screen_query()`（獨立重試迴圈，
  未共用 `_generate`）兩處都要修，兩者是全 codebase 僅有的兩個直接呼叫
  `generate_content` 的地方。**教訓：外部 API 的「暫時性錯誤」不能只
  防「快速回錯誤碼」，也要防「掛住不回應」——沒有逾時的重試迴圈在
  對方掛住時等同於沒有上限；只要呼叫端活在一個有時效性視窗裡（本例是
  Discord 15 分鐘 webhook token，但排程 job 的合理執行時間、使用者能
  接受的等待時間都是同一類約束），重試邏輯的「最差情況總耗時」必須
  算得出來、且要小於那個視窗，否則重試次數/退避秒數設得再合理也可能
  被單次掛住直接打穿**。

## 12. 模組 H 夜掃改版（2026-08-13）：從「五關全過」到「評分排名」

**症狀**：長期回報「今日無符合條件的標的」；偶爾有結果時清單被台積電、
日月光這類權值股佔滿。

**根因有兩個，彼此獨立：**

1. **五個條件 AND 疊加，在描述一個極罕見的狀態。** 舊版要求「法人連買
   ＋ 營收 YoY>20% 且 MoM>0 ＋ 窒息量 ＋ MACD 綠柱收斂 ＋ KD 低檔金叉」
   同時成立，等於在找「基本面高速成長、法人已連買、但股價沒漲、量還縮、
   MACD 仍在空方、KD 剛好低檔金叉」的股票。每個條件單看都合理，交集卻
   趨近於零。
2. **排序用絕對買超股數，是正規化 bug。** `trust_net_3d` 是買超「股數」，
   而權值股成交量本就是中小型股的數十倍，絕對買超永遠勝出——權值股霸榜
   跟股價高低無關，是排序指標選錯。**當時若用「限制股價上限」去修，只會
   遮住症狀而留下真正的偏誤。**

**改法**：

| 面向 | 舊版 | 新版 |
|---|---|---|
| 判定方式 | 五關全過（布林 AND） | 護欄排除 + 100 分評分排名 |
| 排序 | 投信近 3 日買超股數（絕對值） | （投信+外資 5 日淨買超）÷ 當日成交量（相對強度） |
| 法人 | 投信連 3 買 OR 外資連 2 買（硬條件） | 0~6 分偏多評分，門檻 2 分 |
| 營收 | YoY>20% **且** MoM>0（硬條件） | YoY>10% 為門檻，MoM 只加分 |
| 技術面 | 量縮＋MACD＋KD 三條全過 | 三選二 |
| 趨勢 | 無 | **收盤 > MA20 為硬門檻**；MA20>MA60 加分 |
| 流動性/風險 | 無 | 成交金額 ≥3000 萬、當日跌幅 >-5%（全市場快照階段判定） |
| 深度驗證上限 | 40 檔 | 100 檔 |

**幾個關鍵設計決定，改動時務必先讀：**

- **趨勢護欄與 MACD 綠柱互斥，兩者不能並存。** 一檔站上 MA20 的股票
  OSC 多半已翻正；若照抄「加趨勢過濾」卻保留舊的「OSC<0 且連 2 日收斂」，
  命中率會不升反降。因此 `_macd_improving` 只判斷 `OSC 今日 > 昨日`
  （動能是否轉強），不再限制正負號。
- **MA20 > MA60 是加分而非門檻。** 2026-08 大盤自身為 MA20(43,609) <
  MA60(44,475)（自低點修復中、未確認多頭），實跑 12 檔候選有 11 檔
  「月線之上、季線未過」。若設為硬門檻會只剩 1 檔，等於換個方式回到 0 檔。
  **這個參數的鬆緊跟大盤結構強相關，市場轉多後應重新檢視。**
- **量縮改為區間 [0.4, 0.8]。** 舊版只要求 <1.0，0.99（根本沒縮）與
  0.2（失量、無人接手）同等對待，兩者都不是「賣壓退潮」。
- **保留關注門檻，不做「每天硬湊 TOP N」。** 未達 60 分時照實回報並標示
  「未達門檻、非推薦」，與「數據源故障 ≠ 零檔通過」是同一個原則：
  機器人不該為了每天有輸出而讓分數失去意義。
- **流動性/重挫護欄放在 FinMind 之前。** 資料來自 TWSE `STOCK_DAY_ALL`
  ＋ TPEx `tpex_mainboard_daily_close_quotes`（皆免費、零 FinMind 消耗），
  等於讓 `DEEP_CAP` 的每一格都花在買得起、賣得掉的標的上。

**已知的待觀察項（2026-08-13 實跑）**：12 檔候選全部落在 60.0 分整數上，
因為權重多為 5 的倍數、且它們缺少的項目一致（投信、MA20>MA60、MACD）。
門檻正好壓在密集群上，權重微調會讓整批進出。另外初篩門檻 2 分讓「外資
單獨買超」即可過關，實質上目前是外資選股、投信參與度低。兩者均為已知
且刻意保留，待累積實際輸出後再調。

**⚠️ 所有權重與門檻都是策略假設，尚未經回測驗證。** 調整前後若要比較
優劣，唯一可靠的方式是拿歷史資料回測，而不是憑單日輸出的觀感。

## 13. 文件地圖

```
docs/
  ARCHITECTURE.md              ← 本檔（全局地圖）
  handoff/                     ← 交接文件（看最新日期那份）
  superpowers/specs/           ← 各功能設計決策 (brainstorming 產出)
  superpowers/plans/           ← 逐步實作計畫 (可交給低階模型照抄執行)
```

大型功能的開發流程：brainstorming（釐清需求+設計）→ spec → plan →
feature branch + TDD → 全套測試綠 → merge main → push。
