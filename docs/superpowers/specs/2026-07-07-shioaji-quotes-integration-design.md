# Shioaji 行情整合設計（只接行情/查詢，不含下單）

日期：2026-07-07
狀態：使用者已核准設計方向（方案一：批次 snapshot 輪詢）

## 背景與目標

bot 目前盤中行情來源是 yfinance（`services/market.py`），有延遲且偶發抓不到。
永豐金 Shioaji API 已完成認證測試（`scripts/shioaji_cert_test.py`），金鑰在 `.env`。
本次整合目標：**用 Shioaji 交易所級即時報價升級觸價監控與新增 /quote 指令**。

## 範圍

**做：**
- 即時報價（snapshot）取代 yfinance 作為主要盤中價格來源
- 當日 1 分 K（kbars）重採樣 5 分 K，供指標監控使用
- 新增 `/quote <代號>` 即時報價指令
- yfinance 降級備援（Shioaji 故障或未設金鑰時無縫切換）

**不做（明確排除）：**
- 下單功能（含模擬下單）。`simulation=True` 固定預設，僅作行情連線安全帶
- websocket tick 串流（5 分鐘掃描架構用不上，避免流量配額問題）
- 帳務查詢（持倉/損益）

## 架構

### 1. `services/shioaji_client.py`（新增）

懶加載單例連線管理：

- shioaji 為同步阻塞庫 → 所有呼叫以 `asyncio.to_thread` 包裝
- 首次使用才 `login()`；登入以 `asyncio.Lock` 防止並發重複登入
- `simulation=True` 預設，env `SHIOAJI_SIMULATION=false` 可覆蓋
  （模擬模式行情為真實數據，且與 `signed` 狀態無關）
- 呼叫失敗（token 過期/斷線）→ 標記失效，下次呼叫自動重新登入；
  重登失敗則本輪回傳空值交給備援
- 未設 `SHIOAJI_API_KEY`/`SHIOAJI_SECRET_KEY` → 一律回傳空值，
  本地開發不需金鑰即可跑（走 yfinance）

公開介面：
- `async snapshots(tickers: list[str]) -> dict[str, Snapshot]`
  批量即時報價（一次 API 呼叫抓全部監控股）。Snapshot 至少含：
  close(成交價)/change_pct/volume/high/low/buy_price/sell_price
- `async kbars_5m(ticker: str) -> pd.DataFrame`
  當日 1 分 K → 重採樣 5 分 K，欄位對齊現有 `open/high/low/close/volume`
- 上市/上櫃 contract 解析：`api.Contracts.Stocks[ticker]`，查不到回空值

### 2. `services/market.py`（改造成雙源 facade）

- 現有函式簽名不變：`fetch_latest_price`、`fetch_intraday_5m`、`fetch_daily_history`
- 內部改為 Shioaji 優先 → 空值/例外時 fallback yfinance，log 記錄切換
- 新增 `fetch_latest_prices(tickers) -> dict[str, float]`（批量版，走 snapshots）
- `fetch_daily_history`（日 K 歷史）維持 yfinance，Shioaji kbars 只有近期數據

### 3. `cogs/alerts.py`（最小改動）

- 觸價監控改用批量 `fetch_latest_prices()`：一輪掃描一次 API 呼叫
- 指標監控（KD/均線）繼續用 `fetch_intraday_5m()`，來源自動升級為 Shioaji

### 4. `cogs/quote.py`（新增）

- `/quote <代號>`：即時報價 Embed — 成交價、漲跌%、成交量、最高/最低、
  買一/賣一價、數據時間戳；footer 標註數據來源（Shioaji/yfinance）

### 5. 設定與依賴

- `config.py`：`SHIOAJI_API_KEY`、`SHIOAJI_SECRET_KEY`、`SHIOAJI_SIMULATION`（預設 true）
- `requirements.txt`：加 `shioaji>=1.2`
  （先前「不加入 requirements」的決策僅適用於認證測試腳本階段；
  整合進 bot 本體後即為 runtime 依賴，Zeabur Docker 建置需要）
- `.env.example`：補 `SHIOAJI_SIMULATION` 說明
- `README.md`：技術棧與指令表更新

## 錯誤處理

| 情境 | 行為 |
|---|---|
| 未設金鑰 | shioaji_client 全部回空值，market.py 走 yfinance，不 log error |
| 登入失敗/連線中斷 | 該輪 fallback yfinance；下次呼叫自動重登 |
| contract 查無代號 | 回空值 → fallback yfinance（含上櫃 .TWO 情境） |
| 非交易時段 | snapshot 回上一盤數據，照常顯示（Embed 有時間戳可辨識） |

## 風險與限制

- Shioaji 同帳號併發 session 有上限：bot 維持單一長連線，
  認證測試腳本勿與 bot 同時跑
- 行情 API 有每日流量配額：snapshot/kbars 輪詢量級遠低於配額，
  但嚴禁在迴圈裡對全市場逐檔呼叫
- 金鑰具交易權限：程式內不引入任何 `place_order` 路徑，
  `simulation=True` 為第二道保險

## 測試

- pytest：kbars 重採樣邏輯、facade fallback 順序（mock shioaji/yfinance）、
  未設金鑰時的降級行為
- 本地冒煙：交易時段內跑 snapshot(2330) 與 /quote 實測
- 既有 34 個 pytest 不得退步
