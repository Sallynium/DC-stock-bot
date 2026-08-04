# 開發交接：全專案效能優化掃描（2026-07-19）

日期：2026-07-19
用途：接手時貼一句「讀 docs/ARCHITECTURE.md 和這份 handoff」即可上手。

## 一句話狀態

全專案優化掃描的 **7 個 commit 已全部完成、驗證通過、直接 commit 在 `main`**
（本輪為既有行為的優化重構，無新功能、無 schema 變更，未開 feature branch）。
沒有未完成的半成品；「當時決定不做」的項目見下方清單。

## 這一輪在做什麼、為什麼

使用者要求「整個專案掃一次，看哪裡可以優化」。逐檔讀完全部
~3,500 行原始碼後列出優化清單、經使用者同意後逐項實作。
每項改動獨立 commit、改完即跑全套測試（115 個，全綠）。

## 已完成（7 個 commit，全在 main）

| Commit | 內容 | 影響 |
|---|---|---|
| `90bd486` | 新增 `.dockerignore`；移除沒 import 的 `ta` 依賴；pytest 拆到 `requirements-dev.txt` | image 不再打包 `.venv`/`.git`/`tests`/`docs`（原本數百 MB）；production 不裝測試工具 |
| `4fba292` | twse/finmind 改用模組級共用 `aiohttp.ClientSession`（lazy 單例，`bot.close()` 釋放） | 一輪 `/夜掃` 約 10 個 TWSE/TPEx + 最多 80 個 FinMind 請求，不再每請求重建 TCP/TLS |
| `179beef` | retry 迴圈最後一次失敗後不再退避 sleep | FinMind 失敗場景原本最後多睡 32 秒（2×2⁴）、TWSE 多睡 8 秒 |
| `db33ffc` | `context_builder` 三個入口改 `asyncio.gather` 並發抓數據 | `/why` 原本 4 個 FinMind 呼叫串行，回應時間約減半 |
| `643caf7` | 盤後日報改「同股只建一次報告、多頻道共發」 | 同股被 N 頻道追蹤原本重打 N×4 個 FinMind 呼叫 |
| `78ff986` | 盤中掃描逐檔改 `gather` + `Semaphore(5)`（`SCAN_CONCURRENCY`）；market.py yfinance 備援也改並發 | 監控股多時單輪掃描不再逼近 5 分鐘排程窗口；單檔失敗仍隔離 |
| `f0205ee` | 夜掃三個獨立數據源（universe/T86/TPEx）一起 gather；移除 cogs/screener.py 死碼 guard | universe 走 FinMind 最慢，原本先 await 它才抓另外兩個 |

## 驗證紀錄（接手者可重跑）

- 全套測試：`.venv\Scripts\python.exe -m pytest -q` → **115 passed**
  （每個 commit 當下都跑過一輪全綠才 commit）。
- `bot.py` 過 `py_compile`（bot.py 不在測試覆蓋內，改了 `close()` 與 import）。
- 零下單安全掃描（ARCHITECTURE.md 第 9 節）：
  `Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"`
  → 唯一命中是 shioaji_client.py 註解裡的禁令宣告本身，無實碼。✅
- **未實測的部分**：Docker build（本機沒起 Docker）。`.dockerignore` 是宣告式
  設定風險極低，但下次 Zeabur 部署時留意 build log 的 context 大小是否明顯變小、
  bot 是否正常啟動（requirements.txt 少了 `ta`/pytest，理論上無影響，因為全 codebase
  沒 import 它們）。

## 改動後的新慣例（寫 code 前要知道）

1. **HTTP session 是模組級單例**：`twse._session`／`finmind._session`，
   `_get_session()` lazy 建立，`bot.close()` 統一釋放。
   **不要**改回 `async with aiohttp.ClientSession()` 每請求新建。
2. **測試 mock `ClientSession` 時**要重置單例，照
   `tests/services/test_finmind.py` 開頭的 autouse fixture
   （`monkeypatch.setattr(finmind, "_session", None)`），
   mock session 類別要有 `closed = False` 屬性。
3. **本地開發裝依賴用 `requirements-dev.txt`**（含 pytest）；
   `requirements.txt` 是 production image 用的。
4. 日報的 view（三顆 AI 按鈕）**每則訊息各建一份**、embed 可共用
   ——DynamicItem 無狀態、建構零成本，共用 view 物件反而有跨訊息狀態疑慮。

## 掃描時發現、但決定「不做」的項目（含理由，之後別重複研究）

| 項目 | 不做的理由 |
|---|---|
| tpex.py 引用 twse 私有函式 `_get_json`/`_to_num`/`_collect_days` | 抽共用 `services/http.py` 會動到 test_tpex/test_twse 的 mock seam，收益只有「好看」；共用 session 已在 twse 層解決效能問題 |
| `twse._universe_cache` 手刻快取改 DailyCache | universe 不需要 15:30 換版線（股票池一天一份即可），改了反而一天抓兩次 FinMind |
| `alerts._notify` 每條規則開一個 DB session 逐條 commit | 觸發量極小（一輪頂多幾條），批次化是過度工程 |
| `finmind.fetch_stock_name` miss 時單獨打 API（可重用 universe） | 有 `_name_cache` 頂著，只有每檔第一次會多一個請求 |
| rank.py `_rank_join`/`_rank_ratio` 的 iterrows 向量化 | 全市場約 1,000 列的記憶體內運算，毫秒級，不是瓶頸 |

## 環境地雷（老問題，仍然有效）

- PowerShell 5.1 沒有 `&&`。
- 一律用 `.venv\Scripts\python.exe`，PATH 上裸的 `python` 是沒裝依賴的
  D:\Python36（實為 3.13.2）。
- Windows 主控台 cp950：印中文腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- Python 3.13 連證交所要清 `VERIFY_X509_STRICT` 旗標（services/twse.py
  已處理，勿動）。
- FinMind 免費版不能查全市場快照（Sponsor 專屬），全市場一律走 TWSE。

## 給接手者的一句話起手式

「讀 [docs/ARCHITECTURE.md](../ARCHITECTURE.md) 和這份 handoff，
main 是乾淨的、115 個測試全綠，直接接著做新需求即可；
動到 twse/finmind 的 HTTP 層前先看上面『改動後的新慣例』。」
