# /推薦 自然語言自訂條件選股 — 設計 Spec

日期：2026-07-10
狀態：使用者已核准設計方向（Gemini structured output 翻譯層 + 白名單因子 DSL）

## 背景與目標

現有 `/filter` 只有三種寫死策略。本功能讓使用者用白話自訂條件
（例：「外資進場量跟投信差距最懸殊的」），AI 理解後執行真實數據篩選。

三段式架構（已與使用者對齊，見長期記憶 `nl-screening-feature-queued`）：

1. **翻譯**：Gemini structured output 把白話翻成「白名單因子 DSL」——
   `response_schema` 的因子名用 enum 鎖死，AI 只能從既有數據源的因子挑選，
   翻不出來的條件只能寫進 `unsupported` 欄位，從結構上杜絕硬編數據。
2. **執行**：Python 對 TWSE/FinMind 現有管線做向量化過濾與排序。
3. **決選**：Gemini 對候選前 15 檔做綜合評析，選出使用者指定的 N 檔。

## 指令介面

```
/推薦 條件:<自由文字，必填> 檔數:<1-10，預設 5>
```

Discord slash command 支援中文指令名。回應必 defer（快照條件 5-10 秒；
含深度因子 1-2 分鐘）。

## DSL 定義

Gemini 翻譯輸出（JSON，schema 強制）：

```json
{
  "filters": [{"factor": "<因子名>", "op": ">|>=|<|<=|==|!=", "value": 0}],
  "sort": {"factor": "<因子名>", "direction": "desc|asc"},
  "t86_days": 1,
  "interpretation": "把「最懸殊」解讀為外資與投信買賣超張數差的絕對值，取最大者",
  "unsupported": ["投顧買賣超：台灣無此公開數據，已改用投信買賣超替代"]
}
```

- `filters` 可為空（純排序）；`sort` 必填。
- `t86_days`（1-5，預設 1）：法人因子的回溯累計天數。
- `value` 為數字；`industry`、`ma_bullish` 例外（字串/布林，op 限 `==`/`!=`）。
- `interpretation` 必填：AI 對模糊語句的解讀，會印在 Embed 讓使用者驗證。
- 翻譯後 `filters` 為空且 `sort` 缺失 → 視為「無法對應」，回覆因子選單。

## 白名單因子

### 快照層（全市場向量化，一次快照全算）

| 因子名 | 語義 | 數據源 |
|---|---|---|
| `close` | 收盤價（元） | STOCK_DAY_ALL |
| `change_pct` | 今日漲跌幅（%） | STOCK_DAY_ALL |
| `volume_lots` | 今日成交量（張） | STOCK_DAY_ALL |
| `market_cap` | 市值（億元）＝發行股數×收盤價 | MI_QFIIS × STOCK_DAY_ALL |
| `per` / `pbr` / `dividend_yield` | 本益比 / 淨值比 / 殖利率（%） | BWIBBU_ALL |
| `foreign_net_lots` | 外資買賣超（張，依 t86_days 累計） | T86 |
| `trust_net_lots` | 投信買賣超（張，依 t86_days 累計） | T86 |
| `foreign_trust_gap_lots` | 外資與投信買賣超差距的絕對值（張） | T86 |
| `foreign_buy_streak` | 外資連續買超天數（0-5） | T86 |
| `trust_buy_streak` | 投信連續買超天數（0-5） | T86 |
| `foreign_ratio` | 外資持股比例（%） | MI_QFIIS |
| `foreign_ratio_delta` | 外資持股比例較前一交易日增減（百分點） | MI_QFIIS ×2 日 |
| `industry` | 產業別（字串等值） | get_universe() |

### 深度層（FinMind 逐檔查，僅對快照初篩後前 30 檔計算）

| 因子名 | 語義 | 數據源 |
|---|---|---|
| `ma_bullish` | 布林：收盤 > MA5 > MA20 > MA60 | fetch_daily_price(120d) |
| `volume_ratio_5d` | 今日量 ÷ 前 5 日均量 | fetch_daily_price(15d) |
| `revenue_yoy` | 最新月營收年增率（%） | fetch_month_revenue |
| `eps_positive_quarters` | 近四季 EPS > 0 的季數（0-4） | fetch_financial_statements |

深度層規則：
- 出現任何深度因子（filter 或 sort）→ 先用快照層 filters 過濾，
  依「快照層 sort 因子（若 sort 是深度因子則改用今日成交量 desc）」
  取前 30 檔，逐檔計算深度因子（併發閘門 3）後再過濾/排序。
- Embed 註記「深度條件僅驗證初篩前 30 檔」。
- 涵蓋範圍：上市普通股（快照數據源皆為 TWSE，上櫃不在內）。Embed footer 註明。

## 模組設計

### `services/nl_screener.py`（新增）

- `FACTORS` registry：因子名 → (層級, 中文描述, 需要的數據源, 值型別)。
  翻譯 schema 的 enum 與因子選單訊息皆由此產生（單一事實來源）。
- `ScreenQuery` dataclass：驗證後的 DSL（`parse_query(raw: dict) -> ScreenQuery`，
  未知因子/非法 op/型別不符在此擋下）。
- `execute(query: ScreenQuery) -> ScreenOutcome`：
  依 query 用到的因子 **lazy** 抓數據（asyncio.gather；全部已有 DailyCache），
  建全市場 DataFrame → 向量化 filter → 深度層（如有）→ sort →
  候選前 15 檔（含每檔 facts：DSL 引用到的因子實際數值）。
- `ScreenOutcome`：`data_date`（空字串＝數據源故障）、`passed`（通過檔數）、
  `candidates: list[Candidate]`、`deep_check_note`（有無前 30 檔限制）。

### `services/gemini_ai.py`（擴充）

- `translate_screen_query(text: str) -> dict | None`：
  `GEMINI_MODEL`（flash）+ `response_mime_type="application/json"` +
  `response_schema`（因子 enum 由 FACTORS 生成）+ temperature 0。
  失敗回 None。
- `pick_three()` 泛化：抽出 `pick_top(context, count)`（prompt 的「3 檔」
  改為參數），`pick_three(context) = pick_top(context, 3)`，`/filter` 行為不變。

### `cogs/recommend.py`（新增）

`/推薦` 指令：defer → 翻譯 → parse → execute → `pick_top(context, 檔數)` →
Embed。Embed 內容：AI 決選文（description）、🧠 條件解讀（interpretation）、
⚠️ 不支援條件（unsupported，如有）、📊 通過 N 檔 → 決選 M 檔（基準日）、
深度檢查註記（如有）、免責 footer（同 /filter）。
註冊進 `bot.py` COGS。

## 錯誤處理

| 情境 | 行為 |
|---|---|
| Gemini 翻譯失敗（API 錯誤） | ⚠️ 訊息請稍後再試 |
| DSL 無法對應任何因子 | 回覆「條件無法對應可用數據」+ 由 FACTORS 生成的因子選單 + unsupported 說明 |
| parse_query 驗證失敗（AI 輸出不合法） | 同上（視為無法對應） |
| 數據源故障（data_date 空） | 沿用 /filter 的「數據源異常」訊息，區分於「0 檔通過」 |
| 通過 0 檔 | 誠實回報 + 印出 interpretation 讓使用者調整語句 |
| 結果快取 | 不做（NL 條件每次不同）；底層快照皆有 DailyCache，重複查詢不耗數據額度 |

## 安全與成本

- 零下單路徑（延續全專案鐵則）；Gemini 只能從候選清單選股、嚴禁虛構數據。
- 每次呼叫 = 2 次 Gemini（flash 翻譯 + pro 決選）+ 0～數十次 FinMind 個股查詢
  （僅深度因子觸發，上限 30 檔，配額安全）。
- 免責聲明 footer 與 /filter 一致。

## 測試

- registry 一致性：翻譯 schema enum 與 FACTORS 完全同步（防止兩處漂移）。
- `parse_query`：合法 DSL、未知因子、非法 op、型別錯誤。
- `execute` 純函式測試（合成 DataFrame 注入，mock 數據層）：
  快照過濾、gap/streak 計算、t86_days 累計、深度層前 30 檔上限、排序方向。
- `pick_top` 泛化後 `/filter` 既有測試不得退步。
- cog：embed 組裝（interpretation/unsupported 呈現）、翻譯失敗路徑。
- Gemini 翻譯品質屬 prompt 調校，不納入自動化測試；上線後以真實語句人工驗證。

## 非目標

回測、下單、上櫃快照覆蓋、結果快取、多條件 OR 邏輯（v1 全為 AND）。
