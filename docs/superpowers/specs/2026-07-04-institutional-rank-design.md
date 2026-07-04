# 券商級籌碼深度排行模組設計

## 目標

新增三個 Discord Slash Command，提供全市場籌碼排行 Top 10，並在每份排行 Embed
下方附上「🤖 Gemini 資金流向解析」按鈕，點擊後由 Gemini 分析榜單十檔個股的
共同產業族群性，快速抓出當前市場主流題材。

- `/rank_join`：外資與投信今日同步買超排行（張數 + 金額）
- `/rank_ratio`：外資持股比例日增幅排行（中小型股，市值 < 100 億）
- `/rank_breakout`：帶量突破排行（成交量 > 5 日均量 3 倍 且 漲幅 > 3%）

## 範圍與資料來源決策

專案已用 `services/twse.py`（TWSE OpenAPI + rwd JSON 接口）解決「FinMind 免費版
不開放全市場快照」的問題（見 [[finmind-free-tier-limits]]），`/filter` 選股引擎
即是此模式的先例。本次三個排行榜沿用同一路線：

- **不接 Shioaji**：已查證 Shioaji 全文件（含 `api.scanners()`）不含三大法人
  買賣超或持股比例數據，即使日後取得永豐金 API 憑證也無法用 Shioaji 實作
  `/rank_join`、`/rank_ratio`；`/rank_breakout` 雖可用 Shioaji 的
  `VolumeRank`/`ChangePercentRank` scanner，但其 `volume_ratio` 欄位是「今日
  vs 昨日」單日比值，不符合本規格「5 日均量 3 倍」的定義，仍需自行用歷史
  K 棒運算。三個命令因此統一先用 TWSE，不等待 Shioaji 憑證。
- **不含上櫃 (TPEx)**：本次僅涵蓋上市 (TWSE)，與 `/filter` 範圍一致。TPEx 三大
  法人買賣超走完全不同的 domain/JSON 欄位/日期格式，且會使每個命令的 API
  呼叫量翻倍，列為後續擴充項目。
- **`/rank_ratio` 誠實標示為「外資持股比例」**：TWSE `MI_QFIIS` 只公開外資及
  陸資持股比例，並無投信/自營商的全市場持股比例資料集；Embed 標題與說明
  文字需明確寫「外資持股比例」而非「三大法人持股比例」，避免誤導。

## 資料層：`services/twse.py` 新增函式

沿用既有 `_get_json`（含指數退避重試）與 ROC 日期轉換慣例。

```python
async def fetch_stock_day_all() -> pd.DataFrame:
    """全市場最新交易日收盤行情快照 (STOCK_DAY_ALL)。

    回傳欄位：stock_id / name / close / change_pct / volume / date。
    change_pct 由 STOCK_DAY_ALL 的絕對價差 Change 換算：
    change_pct = Change / (Close - Change) * 100。

    注意：此 OpenAPI 端點固定回傳「最新一個交易日」，不支援 date 參數查詢
    歷史快照（實測 ?date=20260701 仍回傳最新日期資料，參數被忽略）。
    因此無法比照 fetch_t86_days 往回收集歷史全市場快照；/rank_breakout
    的 5 日均量改採兩段式作法，見下方服務層設計。
    """

async def fetch_qfiis(day: date) -> pd.DataFrame:
    """全市場外資及陸資持股統計快照 (MI_QFIIS)。
    回傳欄位：stock_id / foreign_ratio / shares_outstanding / date。
    """

async def fetch_qfiis_days(need: int, max_back: int = 12) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的 QFIIS 快照（最新在前），供日增幅運算。"""
```

### 共用重構：股票池 `get_universe()`

`_get_universe()`（排除 ETF/ETN/權證/特別股，只留四位數普通股）目前是
`services/screener.py` 的私有函式，呼叫 `finmind.fetch_all_stock_info()`。
三個新排行命令都需要同一份股票池，因此將其提升為公開函式移至
`services/twse.py`（與其他全市場資料函式放一起），`screener.py` 改為
`from services.twse import get_universe` 匯入使用，避免三份重複邏輯。
快取行為（當日快取 `_universe_cache`）不變。

## 服務層：`services/rank.py`（新檔，仿照 `services/screener.py` 結構）

```python
@dataclass
class RankItem:
    ticker: str
    name: str
    industry: str       # 供 Gemini 主題分析用；screener.Candidate 沒有此欄位
    score: float         # 排序依據（依命令而定：金額/比例增幅/量增倍數）
    facts: list[str]     # Embed 顯示用的關鍵數據行

@dataclass
class RankResult:
    rank_type: str
    data_date: str
    items: list[RankItem]

_rank_cache: dict[str, tuple[date, RankResult]] = {}   # 當日快取，同 screener 模式

async def run_rank(rank_type: str) -> RankResult: ...  # value/momentum/dividend 風格的 dispatch
```

### `/rank_join`：外資+投信同步買超 Top 10

1. 併發取得：`get_universe()`、今日 `fetch_t86(today)`、今日
   `fetch_stock_day_all()`。
2. 過濾至股票池內、且 `foreign_net > 0 AND trust_net > 0`（與既有 momentum
   策略的「雙同步買超」邏輯一致）。
3. 張數 = `(foreign_net + trust_net) / 1000`；
   金額（元）= 張數 × 1000 × `ClosingPrice`（以今日收盤價估算金額，因 T86
   本身不揭露成交均價）。
4. 依金額 descending 排序，取前 10。
5. facts 範例：`"外資買超 1,234 張、投信買超 567 張，合計 1,801 張"`、
   `"合計買超金額約 3.6 億元（以今日收盤價估算）"`。

### `/rank_ratio`：外資持股比例日增幅 Top 10（市值 < 100 億）

1. 併發取得：`get_universe()`、`fetch_qfiis_days(need=2)`（今日 + 前一交易日
   兩天）、今日 `fetch_stock_day_all()`。
2. 市值 = `shares_outstanding × ClosingPrice`；篩選市值 < 100 億元。
3. Δ比例（百分點）= 今日 `foreign_ratio` − 前一日 `foreign_ratio`。
4. 依 Δ比例 descending 排序，取前 10。
5. facts 範例：`"外資持股比例 12.34%，較前一交易日 +0.85 個百分點"`、
   `"市值約 45.2 億元（中小型股）"`。
6. Embed 標題／說明明確標示「外資持股比例」（見上方範圍決策）。

### `/rank_breakout`：帶量突破 Top 10

`fetch_stock_day_all()` 只回傳最新一個交易日（OpenAPI 不支援歷史 date
查詢，見上方 twse.py 函式註解），無法比照 `fetch_t86_days` 往回收集 5 日
全市場快照。改採與既有 `_screen_value`/`_screen_momentum` 相同的「全市場
粗篩 + 個股級精篩」兩段式作法：

1. **第一階段（全市場，零額外請求）**：`get_universe()` + 今日
   `fetch_stock_day_all()`，篩選股票池內、今日 `change_pct > 3` 的標的，
   依 `change_pct` descending 排序，取前 `MAX_DEEP_CHECK`（30）檔進入第二階段。
2. **第二階段（個股級，併發閘門 `CONCURRENCY=3`，與 screener.py 一致）**：
   對每檔候選呼叫既有 `finmind.fetch_daily_price(ticker, days=10)`，取歷史
   日 K；按日期排序後，若資料筆數 < 6（不足 5 日均量 + 今日）則捨棄；
   5 日均量 = 排除最新一筆（今日）後、往前 5 筆 volume 的平均；
   量增倍數 = 今日 `fetch_stock_day_all()` 的 volume ÷ 5 日均量。
3. 篩選：量增倍數 > 3（`change_pct > 3` 已於第一階段篩過）；依量增倍數
   descending 排序，取前 10。
4. facts 範例：`"今日成交量為 5 日均量的 4.2 倍"`、`"今日漲幅 +6.8%"`。

### 快取與併發

- 三個命令皆採當日快取（同 `_screen_cache` 模式），同一天重複查詢零額外
  API 消耗。
- `industry` 欄位直接取自 `get_universe()` 附帶的產業別資料（`screener.py`
  目前已在建立股票池時讀取 `industry_category`，需將此資訊一併帶出，而非
  僅回傳 `{代號: 名稱}`；因此 `get_universe()` 回傳型別將從
  `dict[str, str]` 擴充為 `dict[str, tuple[str, str]]`（名稱, 產業別），
  `screener.py` 既有呼叫點同步微調解構）。

## Discord 與 Gemini 層

### `cogs/rank.py`（新檔）

三個 `app_commands.command`：`/rank_join`、`/rank_ratio`、`/rank_breakout`。
共用流程：

```
defer(thinking=True)
  → result = await rank.run_rank(rank_type)
  → 若 result.items 為空 → 回覆「今日無標的通過篩選」Embed（同 /filter 空結果慣例）
  → 組出 Top 10 Embed（依命令標題/欄位不同）
  → context = 打包 items 為 Gemini 用的文字（含 industry）
  → view = RankThemeView(rank_type_label, context)
  → followup.send(embed=embed, view=view)
```

`RankThemeView`：一般 `discord.ui.View`（**非** `ai_analysis.py` 的
`DynamicItem` 持久化模式 — 該模式是為了讓日報訊息在 bot 重啟數天後仍可互動；
排行榜資料本身就是當日快照、當日快取，沒有跨重啟互動的需求，用一般
View + closure 捕捉 context 字串即可，更簡單）。

按鈕 callback：

```
defer(thinking=True)
  → analysis = await gemini_ai.analyze_theme(context)
  → followup.send(embed=<Gemini 分析結果 Embed>)
```

### `services/gemini_ai.py` 新增

```python
THEME_SYSTEM_PROMPT = (
    "你是一位頂尖的產業趨勢分析師。使用者會提供一份台股排行榜前十名清單，"
    "內含每一檔的代號、名稱、產業別與關鍵數據。"
    "請找出這十檔股票的共同產業族群性或概念題材，"
    "一句話點出當前市場資金正在集體湧入哪個主流題材，"
    "並簡短說明支撐這個推論的 2-3 個具體證據（引用清單中的個股與數據）。"
    "嚴禁虛構清單以外的資訊。全文控制在 400 字以內。"
)

async def analyze_theme(context: str) -> str:
    """資金流向題材解析（模組 F 按鈕用）。失敗回傳 ⚠️ 開頭訊息，慣例同 analyze/pick_three。"""
```

### `bot.py`

`COGS` 新增 `"cogs.rank"`。

## 錯誤處理

- 沿用既有慣例：TWSE 請求失敗回空 DataFrame（`_get_json` 的重試/退避已處理）；
  服務層對空資料回傳 `RankResult(rank_type, "", 0, [])`，cog 層顯示「今日無
  標的通過篩選」而非拋錯。
- Gemini 呼叫失敗回傳 `⚠️` 開頭訊息，不快取（同現有 `analyze`/`pick_three`
  慣例），使用者可重新點擊按鈕重試。

## 測試計畫

- `services/twse.py` 新函式：mock `_get_json` 回傳固定 payload，驗證欄位轉換
  （ROC 日期、Change→change_pct 換算、數字解析）。
- `services/rank.py` 三個排行函式：mock `twse`/`get_universe` 依賴，驗證篩選
  條件（雙同步買超、市值門檻、量增+漲幅雙條件）與排序正確性；驗證當日快取
  行為（第二次呼叫不重新觸發 mock）。
- `cogs/rank.py`：驗證空結果分支的 Embed 文案；驗證 `RankThemeView` 按鈕
  callback 呼叫 `gemini_ai.analyze_theme` 並正確組出 followup Embed。
