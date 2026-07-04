# 券商級籌碼深度排行模組 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 `/rank_join`、`/rank_ratio`、`/rank_breakout` 三個 Discord Slash
Command，各自產出全市場籌碼排行 Top 10 Embed，並附上「🤖 Gemini 資金流向解析」
按鈕觸發共同產業族群性分析。

**Architecture:** 沿用 `/filter` 選股引擎已驗證的路線 — 全市場數據一律走
`services/twse.py`（FinMind 免費版不開放全市場快照），個股級精篩才用
`services/finmind.py`。三個排行榜的服務層邏輯集中在新檔 `services/rank.py`，
與 `services/screener.py` 平行、結構相仿。Discord 層在新檔 `cogs/rank.py`，
沿用 `/filter` 的 defer → 查詢 → Embed 慣例，按鈕使用一般
`discord.ui.View`（非 `ai_analysis.py` 的跨重啟持久化 `DynamicItem` 模式，
因排行資料本身是當日快照，沒有跨重啟互動需求）。

**Tech Stack:** Python 3.13、discord.py、pandas、aiohttp、google-genai、
pytest + pytest-asyncio（本專案目前無任何測試基礎設施，本計畫一併建立）。

**Spec:** `docs/superpowers/specs/2026-07-04-institutional-rank-design.md`

---

## Task 1: 建立 pytest 測試基礎設施

專案目前完全沒有測試（無 `tests/` 目錄、無 pytest 設定、requirements.txt
未列 pytest）。後續任務皆採 TDD，需先建立最小可用的測試骨架。

**Files:**
- Modify: `requirements.txt`
- Create: `pytest.ini`
- Create: `tests/services/test_twse.py`（本任務僅建立一個煙霧測試確認環境可用）

- [ ] **Step 1: 在 requirements.txt 加入 pytest 依賴**

在 `requirements.txt` 最後加入：

```
pytest>=8.0.0
pytest-asyncio>=0.24.0
```

- [ ] **Step 2: 安裝新依賴**

Run: `pip install pytest pytest-asyncio`
Expected: 安裝成功，無錯誤。

- [ ] **Step 3: 建立 pytest.ini**

```ini
[pytest]
asyncio_mode = auto
```

- [ ] **Step 4: 建立煙霧測試確認環境可用**

Create `tests/services/test_twse.py`:

```python
from services import twse


async def test_module_imports():
    assert hasattr(twse, "fetch_t86")
```

- [ ] **Step 5: 執行測試確認環境正常**

Run: `pytest tests/services/test_twse.py -v`
Expected: `1 passed`

- [ ] **Step 6: Commit**

```bash
git add requirements.txt pytest.ini tests/services/test_twse.py
git commit -m "test: add pytest + pytest-asyncio test infrastructure"
```

---

## Task 2: `services/twse.py` — `fetch_stock_day_all()`

全市場最新交易日收盤行情快照，供三個排行命令取得今日收盤價/成交量/漲幅%。
此 OpenAPI 端點**不支援歷史 date 查詢**（實測帶入歷史日期仍回傳最新資料），
只回傳最新一個交易日 — 這點在下面的 docstring 與測試中都要明確反映。

**Files:**
- Modify: `services/twse.py`
- Test: `tests/services/test_twse.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_twse.py`:

```python
from unittest.mock import AsyncMock

import pandas as pd

from services import twse


async def test_fetch_stock_day_all_parses_close_and_change_pct(monkeypatch):
    payload = [
        {
            "Date": "1150703",
            "Code": "2330",
            "Name": "台積電",
            "TradeVolume": "28112178",
            "TradeValue": "665352110",
            "OpeningPrice": "23.10",
            "HighestPrice": "23.90",
            "LowestPrice": "23.10",
            "ClosingPrice": "23.65",
            "Change": "0.5500",
            "Transaction": "8655",
        },
        {
            "Date": "1150703",
            "Code": "2412",
            "Name": "中華電",
            "TradeVolume": "5000000",
            "TradeValue": "500000000",
            "OpeningPrice": "100.00",
            "HighestPrice": "100.00",
            "LowestPrice": "98.00",
            "ClosingPrice": "99.00",
            "Change": "-1.0000",
            "Transaction": "1000",
        },
    ]
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=payload))

    df = await twse.fetch_stock_day_all()

    assert list(df["stock_id"]) == ["2330", "2412"]
    assert df.iloc[0]["close"] == 23.65
    assert df.iloc[0]["date"] == "2026-07-03"
    # prev_close = 23.65 - 0.55 = 23.10 → change_pct = 0.55 / 23.10 * 100
    assert round(df.iloc[0]["change_pct"], 4) == round(0.55 / 23.10 * 100, 4)
    # 中華電 下跌：prev_close = 99.00 - (-1.00) = 100.00 → change_pct = -1%
    assert round(df.iloc[1]["change_pct"], 4) == -1.0
    assert df.iloc[1]["volume"] == 5000000


async def test_fetch_stock_day_all_empty_on_bad_payload(monkeypatch):
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=None))
    df = await twse.fetch_stock_day_all()
    assert df.empty
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_twse.py -v -k fetch_stock_day_all`
Expected: FAIL，`AttributeError: module 'services.twse' has no attribute 'fetch_stock_day_all'`

- [ ] **Step 3: 實作 `fetch_stock_day_all`**

在 `services/twse.py` 的 `fetch_t86` 函式之前加入：

```python
async def fetch_stock_day_all() -> pd.DataFrame:
    """全市場最新交易日收盤行情快照 (STOCK_DAY_ALL)。

    回傳欄位：stock_id / name / close / change_pct / volume / date (ISO)。

    注意：此 OpenAPI 端點固定回傳「最新一個交易日」，不支援 date 參數查詢
    歷史快照（實測帶入歷史日期查詢仍回傳最新資料，參數被忽略）。因此無法
    比照 fetch_t86_days 往回收集歷史全市場快照；需要歷史資料的場景
    (/rank_breakout 的 5 日均量) 改採全市場粗篩 + FinMind 個股級精篩。
    """
    data = await _get_json(f"{OPENAPI_BASE}/exchangeReport/STOCK_DAY_ALL")
    if not isinstance(data, list) or not data:
        return pd.DataFrame()
    rows = []
    for item in data:
        close = _to_num(item.get("ClosingPrice"))
        change = _to_num(item.get("Change"))
        volume = _to_num(item.get("TradeVolume"))
        if close is None or change is None or volume is None:
            continue
        prev_close = close - change
        change_pct = (change / prev_close * 100) if prev_close else 0.0
        rows.append(
            {
                "stock_id": str(item.get("Code", "")).strip(),
                "name": str(item.get("Name", "")).strip(),
                "close": close,
                "change_pct": change_pct,
                "volume": volume,
                "date": _roc_to_iso(str(item.get("Date", ""))),
            }
        )
    return pd.DataFrame(rows)
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_twse.py -v -k fetch_stock_day_all`
Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add services/twse.py tests/services/test_twse.py
git commit -m "feat: add fetch_stock_day_all for market-wide daily quote snapshot"
```

---

## Task 3: `services/twse.py` — `fetch_qfiis()`

全市場外資及陸資持股統計快照 (MI_QFIIS)，供 `/rank_ratio` 使用。與 `fetch_t86`
同一套 rwd JSON 接口模式，支援 `date` 參數查詢歷史交易日。

**Files:**
- Modify: `services/twse.py`
- Test: `tests/services/test_twse.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_twse.py`:

```python
from datetime import date


async def test_fetch_qfiis_parses_ratio_and_shares(monkeypatch):
    payload = {
        "stat": "OK",
        "date": "20260701",
        "fields": [
            "證券代號", "證券名稱", "國際證券編碼", "發行股數",
            "外資及陸資尚可投資股數", "全體外資及陸資持有股數",
            "外資及陸資尚可投資比率", "全體外資及陸資持股比率",
            "外資及陸資共用法令投資上限比率", "陸資法令投資上限比率",
            "與前日異動原因", "最近一次上市公司申報外資及陸資持股異動日期",
        ],
        "data": [
            [
                "1101", "台泥", "TW0001101004", "7,523,181,742",
                "6,531,353,500", "991,828,242", 86.81, 13.18,
                "100.00", "100.00", "", "115/04/28",
            ]
        ],
    }
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=payload))

    df = await twse.fetch_qfiis(date(2026, 7, 1))

    assert df.iloc[0]["stock_id"] == "1101"
    assert df.iloc[0]["shares_outstanding"] == 7523181742
    assert df.iloc[0]["foreign_ratio"] == 13.18


async def test_fetch_qfiis_empty_on_non_trading_day(monkeypatch):
    monkeypatch.setattr(
        twse, "_get_json", AsyncMock(return_value={"stat": "查詢無資料"})
    )
    df = await twse.fetch_qfiis(date(2026, 7, 4))
    assert df.empty
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_twse.py -v -k fetch_qfiis`
Expected: FAIL，`AttributeError: module 'services.twse' has no attribute 'fetch_qfiis'`

- [ ] **Step 3: 實作 `fetch_qfiis`**

在 `services/twse.py` 的 `fetch_t86` 函式之後加入：

```python
async def fetch_qfiis(day: date) -> pd.DataFrame:
    """指定交易日的全市場外資及陸資持股統計快照 (MI_QFIIS)。

    回傳欄位：stock_id / foreign_ratio / shares_outstanding
    (不含 date 欄位，呼叫端已知查詢日期，比照 fetch_t86 的慣例)；
    非交易日回傳空表。
    """
    payload = await _get_json(
        f"{RWD_BASE}/fund/MI_QFIIS",
        params={"date": day.strftime("%Y%m%d"), "response": "json"},
    )
    if not payload or payload.get("stat") != "OK":
        return pd.DataFrame()

    fields: list[str] = payload.get("fields", [])
    try:
        idx_code = fields.index("證券代號")
        idx_shares = fields.index("發行股數")
        idx_ratio = fields.index("全體外資及陸資持股比率")
    except ValueError:
        logger.error("MI_QFIIS 欄位結構變更，實際欄位：%s", fields)
        return pd.DataFrame()

    rows = []
    for row in payload.get("data", []):
        shares = _to_num(row[idx_shares])
        ratio = _to_num(row[idx_ratio])
        if shares is None or ratio is None:
            continue
        rows.append(
            {
                "stock_id": str(row[idx_code]).strip(),
                "foreign_ratio": ratio,
                "shares_outstanding": shares,
            }
        )
    return pd.DataFrame(rows)
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_twse.py -v -k fetch_qfiis`
Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add services/twse.py tests/services/test_twse.py
git commit -m "feat: add fetch_qfiis for foreign shareholding ratio snapshot"
```

---

## Task 4: `services/twse.py` — `fetch_qfiis_days()`

往回收集最近 N 個交易日的 MI_QFIIS 快照，供 `/rank_ratio` 計算日增幅。與
`fetch_t86_days` 結構完全一致（向前逐日探測 + 1.5s 禮貌延遲，跳過非交易日）。

**Files:**
- Modify: `services/twse.py`
- Test: `tests/services/test_twse.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_twse.py`:

```python
async def test_fetch_qfiis_days_skips_empty_days_until_need_met(monkeypatch):
    monkeypatch.setattr(twse.asyncio, "sleep", AsyncMock())
    call_log = []

    async def fake_fetch_qfiis(day):
        call_log.append(day)
        # 模擬第 2 次探測遇到週末無資料；迴圈在「len(days) >= need 才 break」
        # 且判斷點在呼叫之前，因此空資料必須發生在湊滿 need 之前，
        # 否則測試永遠不會走到「跳過空資料」這個分支。
        if len(call_log) == 2:
            return pd.DataFrame()
        return pd.DataFrame([{"stock_id": "1101", "foreign_ratio": 10.0, "shares_outstanding": 100}])

    monkeypatch.setattr(twse, "fetch_qfiis", fake_fetch_qfiis)

    days = await twse.fetch_qfiis_days(need=2)

    assert len(days) == 2
    assert len(call_log) == 3  # 第 2 次探測到空資料被跳過，第 3 次才補滿第二筆
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_twse.py -v -k fetch_qfiis_days`
Expected: FAIL，`AttributeError: module 'services.twse' has no attribute 'fetch_qfiis_days'`

- [ ] **Step 3: 實作 `fetch_qfiis_days`**

在 `services/twse.py` 的 `fetch_qfiis` 函式之後加入：

```python
async def fetch_qfiis_days(need: int, max_back: int = 12) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的 MI_QFIIS 快照 (最新在前)。"""
    days: list[tuple[str, pd.DataFrame]] = []
    probe = date.today()
    for _ in range(max_back):
        if len(days) >= need:
            break
        df = await fetch_qfiis(probe)
        if not df.empty:
            days.append((probe.isoformat(), df))
        # 禮貌性間隔，避免對證交所連續密集請求
        await asyncio.sleep(1.5)
        probe -= timedelta(days=1)
    return days
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_twse.py -v -k fetch_qfiis_days`
Expected: `1 passed`

- [ ] **Step 5: Commit**

```bash
git add services/twse.py tests/services/test_twse.py
git commit -m "feat: add fetch_qfiis_days for multi-day foreign ratio history"
```

---

## Task 5: 共用股票池 `get_universe()` 從 `screener.py` 遷移到 `twse.py`

`services/screener.py` 目前有私有函式 `_get_universe()`，回傳
`dict[str, str]`（{代號: 名稱}）。三個新排行命令都需要同一份股票池，且
Gemini 主題分析按鈕需要「產業別」欄位（`_get_universe` 目前建立股票池時已
讀取 `industry_category` 但沒有回傳出來）。本任務把它提升為公開函式移到
`services/twse.py`，回傳型別擴充為 `dict[str, tuple[str, str]]`
（{代號: (名稱, 產業別)}），並同步更新 `screener.py` 的三處呼叫點。

**Files:**
- Modify: `services/twse.py`
- Modify: `services/screener.py`
- Test: `tests/services/test_twse.py`
- Test: `tests/services/test_screener.py` (new)

- [ ] **Step 1: 寫 twse.get_universe 的失敗測試**

Append to `tests/services/test_twse.py`:

```python
async def test_get_universe_excludes_etf_and_warrants(monkeypatch):
    monkeypatch.setattr(twse, "_universe_cache", None)
    fake_info = pd.DataFrame(
        [
            {"stock_id": "2330", "stock_name": "台積電", "industry_category": "半導體業"},
            {"stock_id": "0050", "stock_name": "元大台灣50", "industry_category": "ETF"},
            {"stock_id": "2412", "stock_name": "中華電", "industry_category": "通信網路業"},
        ]
    )

    async def fake_fetch_all_stock_info():
        return fake_info

    monkeypatch.setattr(twse.finmind, "fetch_all_stock_info", fake_fetch_all_stock_info)

    universe = await twse.get_universe()

    assert set(universe) == {"2330", "2412"}
    assert universe["2330"] == ("台積電", "半導體業")
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_twse.py -v -k get_universe`
Expected: FAIL，`AttributeError: module 'services.twse' has no attribute 'get_universe'`

- [ ] **Step 3: 在 `services/twse.py` 加上 import 與 `get_universe()`**

在檔案開頭的 import 區塊（`import aiohttp` / `import pandas as pd` 之後）加入：

```python
from services import finmind
```

在檔案任一處（建議放在 `fetch_qfiis_days` 之後）加入：

```python
_COMMON_STOCK_RE = r"\d{4}"
_EXCLUDED_CATEGORIES = ("ETF", "ETN", "Index", "大盤", "受益證券")
_universe_cache: tuple[date, dict[str, tuple[str, str]]] | None = None


async def get_universe() -> dict[str, tuple[str, str]]:
    """全市場普通股股票池 {代號: (名稱, 產業別)}，排除 ETF/ETN/權證/特別股
    (四位數代號且非 00 開頭)。/filter 選股引擎與排行榜命令共用同一份股票池。
    """
    global _universe_cache
    today = date.today()
    if _universe_cache and _universe_cache[0] == today:
        return _universe_cache[1]

    df = await finmind.fetch_all_stock_info()
    if df.empty or "stock_id" not in df.columns:
        return {}
    df = df.drop_duplicates("stock_id")
    sid = df["stock_id"].astype(str)
    mask = (
        sid.str.fullmatch(_COMMON_STOCK_RE)
        & ~sid.str.startswith("00")
        & ~df["industry_category"].astype(str).isin(_EXCLUDED_CATEGORIES)
    )
    universe = {
        code: (name, industry)
        for code, name, industry in zip(
            sid[mask],
            df.loc[mask, "stock_name"].astype(str),
            df.loc[mask, "industry_category"].astype(str),
        )
    }
    if universe:
        _universe_cache = (today, universe)
    logger.info("全市場股票池建立完成：%d 檔普通股", len(universe))
    return universe
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_twse.py -v -k get_universe`
Expected: `1 passed`

- [ ] **Step 5: 更新 `services/screener.py` 移除舊實作並改用 `twse.get_universe`**

刪除 `services/screener.py` 中的整段：

```python
_COMMON_STOCK_RE = r"\d{4}"
_EXCLUDED_CATEGORIES = ("ETF", "ETN", "Index", "大盤", "受益證券")
```

（這兩個常數已移至 `twse.py`）以及整個 `_universe_cache` 全域變數宣告
與整個 `_get_universe()` 函式定義（第 93–114 行那段）。

把：

```python
async def run_screen(strategy: str) -> ScreenResult:
```

之前殘留的 `_screen_cache`／`_universe_cache` 宣告行中，只保留：

```python
_screen_cache: dict[str, tuple[date, ScreenResult]] = {}
```

（刪除同一行下方的 `_universe_cache: tuple[date, dict[str, str]] | None = None`）。

把三處 `universe = await _get_universe()` 全部改為：

```python
universe = await twse.get_universe()
```

把三處 `Candidate(ticker, universe[ticker], ...)` 全部改為
`Candidate(ticker, universe[ticker][0], ...)`（`universe[ticker]` 現在是
`(名稱, 產業別)` tuple，`[0]` 取名稱）：

- `_screen_value.check()`: `return Candidate(ticker, universe[ticker][0], float(row["roe_est"]), facts)`
- `_screen_momentum.check()`: `return Candidate(ticker, universe[ticker][0], total_net[ticker], facts)`
- `_screen_dividend.check()`: `return Candidate(ticker, universe[ticker][0], float(row["dividend_yield"]), facts)`

- [ ] **Step 6: 為 screener.py 補一個回歸測試確認重構沒有破壞既有行為**

Create `tests/services/test_screener.py`:

```python
from datetime import date
from unittest.mock import AsyncMock

import pandas as pd

from services import screener


async def test_screen_dividend_uses_universe_name_via_twse(monkeypatch):
    # 年份相對 date.today() 動態計算，避免測試日期寫死導致日後執行時失效
    # (_screen_dividend 的 need_years 是 {this_year-1, ..., this_year-5})
    this_year = date.today().year
    fixture_years = [this_year - i for i in range(1, 6)]

    monkeypatch.setattr(screener, "_screen_cache", {})
    monkeypatch.setattr(
        screener.twse,
        "get_universe",
        AsyncMock(return_value={"2882": ("國泰金", "金融保險業")}),
    )
    monkeypatch.setattr(
        screener.twse,
        "fetch_per_snapshot",
        AsyncMock(
            return_value=pd.DataFrame(
                [{"stock_id": "2882", "PER": 12.0, "PBR": 1.5, "dividend_yield": 6.5, "date": "2026-07-03"}]
            )
        ),
    )
    monkeypatch.setattr(
        screener.finmind,
        "fetch_dividend",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"year": str(y), "CashEarningsDistribution": 1.0}
                    for y in fixture_years
                ]
            )
        ),
    )
    monkeypatch.setattr(
        screener.finmind,
        "fetch_month_revenue",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"revenue_year": this_year - 1, "revenue_month": 5, "revenue": 200},
                    {"revenue_year": this_year, "revenue_month": 5, "revenue": 250},
                ]
            )
        ),
    )

    result = await screener.run_screen("dividend")

    assert len(result.candidates) == 1
    assert result.candidates[0].name == "國泰金"
```

- [ ] **Step 7: 執行完整 screener 與 twse 測試確認通過**

Run: `pytest tests/services/test_twse.py tests/services/test_screener.py -v`
Expected: 全部 PASS

- [ ] **Step 8: Commit**

```bash
git add services/twse.py services/screener.py tests/services/test_twse.py tests/services/test_screener.py
git commit -m "refactor: move get_universe to twse.py and expose industry category"
```

---

## Task 6: `services/rank.py` — 資料結構 + `/rank_join`

新檔，仿照 `services/screener.py` 結構。本任務先建立 `RankItem`/`RankResult`
資料結構，並實作 `_rank_join`（外資+投信今日同步買超，張數+金額）。

**Files:**
- Create: `services/rank.py`
- Test: `tests/services/test_rank.py` (new)

- [ ] **Step 1: 寫 `_rank_join` 的失敗測試**

Create `tests/services/test_rank.py`:

```python
from unittest.mock import AsyncMock

import pandas as pd

from services import rank


def _universe():
    return {
        "2330": ("台積電", "半導體業"),
        "2412": ("中華電", "通信網路業"),
        "1101": ("台泥", "水泥工業"),
    }


async def test_rank_join_filters_both_positive_and_sorts_by_amount(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_t86",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "foreign_net": 2_000_000, "trust_net": 500_000},
                    {"stock_id": "2412", "foreign_net": 100_000, "trust_net": -50_000},  # 投信賣超，剔除
                    {"stock_id": "1101", "foreign_net": 300_000, "trust_net": 200_000},
                ]
            )
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 2.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 0.5, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                ]
            )
        ),
    )

    result = await rank._rank_join()

    assert result.data_date == "2026-07-03"
    tickers = [i.ticker for i in result.items]
    assert tickers == ["2330", "1101"]  # 2412 因投信賣超被剔除
    # 2330: (2,000,000+500,000)/1000 張 = 2500 張 * 1000 * 1000.0 = 25億
    assert result.items[0].facts[0] == "外資買超 2,000 張、投信買超 500 張，合計 2,500 張"
    assert "25.00 億元" in result.items[0].facts[1]


async def test_rank_join_empty_when_no_data(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(rank.twse, "fetch_t86", AsyncMock(return_value=pd.DataFrame()))
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=pd.DataFrame()))

    result = await rank._rank_join()

    assert result.items == []
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_rank.py -v`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.rank'`

- [ ] **Step 3: 建立 `services/rank.py`**

```python
"""模組 F：券商級籌碼深度排行 (/rank_join /rank_ratio /rank_breakout)。

三個排行榜皆採「TWSE 全市場快照 + FinMind 個股級精篩」路線，與 /filter
選股引擎 (services/screener.py) 同一套資料來源策略：FinMind 免費版不開放
全市場快照，全市場數據一律走 services/twse.py。

  rank_join     外資+投信今日同步買超 Top 10（張數+金額，金額以今日收盤價估算）
  rank_ratio    外資持股比例日增幅 Top 10（市值 < 100 億中小型股；TWSE 僅
                公開外資持股比例，投信/自營商無全市場持股比例資料，故
                Embed 誠實標示為「外資」而非「三大法人」）
  rank_breakout 帶量突破 Top 10（今日漲幅 > 3% 且成交量 > 5 日均量 3 倍；
                無全市場歷史快照可用，改採全市場粗篩 + FinMind 個股級精篩
                兩段式作法，與 _screen_value/_screen_momentum 同構）

三個排行皆做當日快取，同一天重複查詢零 API 消耗。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from services import finmind, twse

logger = logging.getLogger(__name__)

MAX_ITEMS = 10       # Embed 顯示的排行榜檔數
MAX_DEEP_CHECK = 30   # rank_breakout 進入 FinMind 個股級驗證的候選上限
CONCURRENCY = 3       # 個股級查詢併發閘門，與 screener.py 一致
MARKET_CAP_CEILING = 100 * 1e8  # rank_ratio 中小型股市值上限 (100 億元)


@dataclass
class RankItem:
    ticker: str
    name: str
    industry: str
    score: float
    facts: list[str] = field(default_factory=list)


@dataclass
class RankResult:
    rank_type: str
    data_date: str
    items: list[RankItem]


_rank_cache: dict[str, tuple[date, RankResult]] = {}


# ── /rank_join：外資+投信今日同步買超 ────────────────────────────


async def _rank_join() -> RankResult:
    universe = await twse.get_universe()
    t86_task = twse.fetch_t86(date.today())
    day_all_task = twse.fetch_stock_day_all()
    t86, day_all = await asyncio.gather(t86_task, day_all_task)
    if t86.empty or day_all.empty or not universe:
        return RankResult("join", "", [])
    data_date = str(day_all["date"].iloc[0])

    t86 = t86.copy()
    t86["stock_id"] = t86["stock_id"].astype(str)
    t86 = t86[t86["stock_id"].isin(universe)]
    t86 = t86[(t86["foreign_net"] > 0) & (t86["trust_net"] > 0)]
    if t86.empty:
        return RankResult("join", data_date, [])

    close_by_id = day_all.set_index(day_all["stock_id"].astype(str))["close"]

    items: list[RankItem] = []
    for _, row in t86.iterrows():
        ticker = str(row["stock_id"])
        close = close_by_id.get(ticker)
        if close is None or pd.isna(close):
            continue
        foreign_lots = int(row["foreign_net"] // 1000)
        trust_lots = int(row["trust_net"] // 1000)
        total_lots = foreign_lots + trust_lots
        amount = total_lots * 1000 * float(close)
        name, industry = universe[ticker]
        facts = [
            f"外資買超 {foreign_lots:,} 張、投信買超 {trust_lots:,} 張，合計 {total_lots:,} 張",
            f"合計買超金額約 {amount / 1e8:.2f} 億元（以今日收盤價 {close:.2f} 估算）",
        ]
        items.append(RankItem(ticker, name, industry, amount, facts))

    items.sort(key=lambda i: i.score, reverse=True)
    return RankResult("join", data_date, items[:MAX_ITEMS])
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_rank.py -v`
Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add services/rank.py tests/services/test_rank.py
git commit -m "feat: add rank.py with rank_join (foreign+trust simultaneous buying)"
```

---

## Task 7: `services/rank.py` — `/rank_ratio`

外資持股比例日增幅 Top 10（市值 < 100 億中小型股）。

**Files:**
- Modify: `services/rank.py`
- Test: `tests/services/test_rank.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_rank.py`:

```python
async def test_rank_ratio_filters_market_cap_and_positive_delta(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_qfiis_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [
                            {"stock_id": "2330", "foreign_ratio": 80.0, "shares_outstanding": 25_900_000_000},  # 大型股，市值超過門檻
                            {"stock_id": "1101", "foreign_ratio": 45.5, "shares_outstanding": 300_000_000},  # 市值 300M*30=90億，< 100億門檻
                        ]
                    ),
                ),
                (
                    "2026-07-02",
                    pd.DataFrame(
                        [
                            {"stock_id": "2330", "foreign_ratio": 79.5, "shares_outstanding": 25_900_000_000},
                            {"stock_id": "1101", "foreign_ratio": 44.0, "shares_outstanding": 300_000_000},
                        ]
                    ),
                ),
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                ]
            )
        ),
    )

    result = await rank._rank_ratio()

    tickers = [i.ticker for i in result.items]
    assert tickers == ["1101"]  # 2330 市值 259 億 > 100 億門檻，剔除
    assert round(result.items[0].score, 2) == 1.5  # 45.5 - 44.0
    assert "45.50%" in result.items[0].facts[0]
    assert "+1.50 個百分點" in result.items[0].facts[0]
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_rank.py -v -k rank_ratio`
Expected: FAIL，`AttributeError: module 'services.rank' has no attribute '_rank_ratio'`

- [ ] **Step 3: 實作 `_rank_ratio`**

在 `services/rank.py` 的 `_rank_join` 函式之後加入：

```python
# ── /rank_ratio：外資持股比例日增幅（市值 < 100 億） ──────────────


async def _rank_ratio() -> RankResult:
    universe = await twse.get_universe()
    qfiis_task = twse.fetch_qfiis_days(need=2)
    day_all_task = twse.fetch_stock_day_all()
    qfiis_days, day_all = await asyncio.gather(qfiis_task, day_all_task)
    if len(qfiis_days) < 2 or day_all.empty or not universe:
        return RankResult("ratio", qfiis_days[0][0] if qfiis_days else "", [])
    data_date, today_df = qfiis_days[0]
    _, prev_df = qfiis_days[1]

    today_df = today_df.copy()
    today_df["stock_id"] = today_df["stock_id"].astype(str)
    today_df = today_df[today_df["stock_id"].isin(universe)]

    prev_ratio = prev_df.set_index(prev_df["stock_id"].astype(str))["foreign_ratio"]
    close_by_id = day_all.set_index(day_all["stock_id"].astype(str))["close"]

    items: list[RankItem] = []
    for _, row in today_df.iterrows():
        ticker = str(row["stock_id"])
        prev = prev_ratio.get(ticker)
        close = close_by_id.get(ticker)
        if prev is None or pd.isna(prev) or close is None or pd.isna(close):
            continue
        market_cap = float(row["shares_outstanding"]) * float(close)
        if market_cap <= 0 or market_cap >= MARKET_CAP_CEILING:
            continue
        delta = float(row["foreign_ratio"]) - float(prev)
        if delta <= 0:
            continue
        name, industry = universe[ticker]
        facts = [
            f"外資持股比例 {row['foreign_ratio']:.2f}%，較前一交易日 {delta:+.2f} 個百分點",
            f"市值約 {market_cap / 1e8:.1f} 億元（中小型股）",
        ]
        items.append(RankItem(ticker, name, industry, delta, facts))

    items.sort(key=lambda i: i.score, reverse=True)
    return RankResult("ratio", data_date, items[:MAX_ITEMS])
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_rank.py -v -k rank_ratio`
Expected: `1 passed`

- [ ] **Step 5: Commit**

```bash
git add services/rank.py tests/services/test_rank.py
git commit -m "feat: add rank_ratio (foreign shareholding ratio delta, small/mid cap)"
```

---

## Task 8: `services/rank.py` — `/rank_breakout`

帶量突破 Top 10：全市場粗篩（今日漲幅 > 3%）+ FinMind 個股級精篩（成交量 >
5 日均量 3 倍），與 `_screen_value`/`_screen_momentum` 同構。

**Files:**
- Modify: `services/rank.py`
- Test: `tests/services/test_rank.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_rank.py`:

```python
async def test_rank_breakout_two_stage_filter(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 40_000_000, "date": "2026-07-03"},
                    {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 1.0, "volume": 1_000_000, "date": "2026-07-03"},  # 漲幅未達 3%，第一階段剔除
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 4.0, "volume": 5_000_000, "date": "2026-07-03"},  # 量增倍數不足，第二階段剔除
                ]
            )
        ),
    )

    async def fake_fetch_daily_price(ticker, days=10):
        if ticker == "2330":
            # 前 5 日均量 10,000,000 → 今日 40,000,000 / 10,000,000 = 4 倍
            volumes = [10_000_000] * 5 + [40_000_000]
        else:  # 1101：前 5 日均量 4,000,000 → 5,000,000 / 4,000,000 = 1.25 倍，不足 3 倍
            volumes = [4_000_000] * 5 + [5_000_000]
        return pd.DataFrame(
            {
                "date": [f"2026-06-{25 + i}" for i in range(6)],
                "volume": volumes,
            }
        )

    monkeypatch.setattr(rank.finmind, "fetch_daily_price", fake_fetch_daily_price)

    result = await rank._rank_breakout()

    tickers = [i.ticker for i in result.items]
    assert tickers == ["2330"]
    assert result.items[0].facts[0] == "今日成交量為 5 日均量的 4.0 倍"
    assert result.items[0].facts[1] == "今日漲幅 +5.00%"
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_rank.py -v -k rank_breakout`
Expected: FAIL，`AttributeError: module 'services.rank' has no attribute '_rank_breakout'`

- [ ] **Step 3: 實作 `_rank_breakout`**

在 `services/rank.py` 的 `_rank_ratio` 函式之後加入：

```python
# ── /rank_breakout：帶量突破（全市場粗篩 + FinMind 個股精篩） ─────


async def _rank_breakout() -> RankResult:
    universe = await twse.get_universe()
    day_all = await twse.fetch_stock_day_all()
    if day_all.empty or not universe:
        return RankResult("breakout", "", [])
    data_date = str(day_all["date"].iloc[0])

    df = day_all.copy()
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[df["stock_id"].isin(universe)]
    df = df[df["change_pct"] > 3]
    if df.empty:
        return RankResult("breakout", data_date, [])
    shortlist = df.sort_values("change_pct", ascending=False).head(MAX_DEEP_CHECK)

    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(row: pd.Series) -> RankItem | None:
        ticker = str(row["stock_id"])
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=10)
        if price.empty or len(price) < 6:
            return None
        price = price.sort_values("date").reset_index(drop=True)
        prior_5 = price["volume"].astype(float).iloc[-6:-1]
        avg5 = float(prior_5.mean())
        if avg5 <= 0:
            return None
        today_volume = float(row["volume"])
        ratio = today_volume / avg5
        if ratio <= 3:
            return None
        name, industry = universe[ticker]
        facts = [
            f"今日成交量為 5 日均量的 {ratio:.1f} 倍",
            f"今日漲幅 {row['change_pct']:+.2f}%",
        ]
        return RankItem(ticker, name, industry, ratio, facts)

    results = await asyncio.gather(*(check(row) for _, row in shortlist.iterrows()))
    items = sorted((i for i in results if i), key=lambda i: i.score, reverse=True)
    return RankResult("breakout", data_date, items[:MAX_ITEMS])
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_rank.py -v -k rank_breakout`
Expected: `1 passed`

- [ ] **Step 5: Commit**

```bash
git add services/rank.py tests/services/test_rank.py
git commit -m "feat: add rank_breakout (volume surge + price gain two-stage filter)"
```

---

## Task 9: `services/rank.py` — `run_rank()` 當日快取 dispatch + `build_theme_context()`

**Files:**
- Modify: `services/rank.py`
- Test: `tests/services/test_rank.py`

- [ ] **Step 1: 寫失敗測試**

Append to `tests/services/test_rank.py`:

```python
async def test_run_rank_caches_same_day_result(monkeypatch):
    monkeypatch.setattr(rank, "_rank_cache", {})
    # run_rank 只快取「非空」結果 (與 screener.py 的 if result.candidates 慣例一致)，
    # 這裡用非空 items 才能驗證第二次呼叫確實命中快取。
    fake_result = rank.RankResult(
        "join", "2026-07-03", [rank.RankItem("2330", "台積電", "半導體業", 1.0, ["fact"])]
    )
    mock_runner = AsyncMock(return_value=fake_result)
    monkeypatch.setattr(rank, "_rank_join", mock_runner)

    first = await rank.run_rank("join")
    second = await rank.run_rank("join")

    assert first is fake_result
    assert second is fake_result
    mock_runner.assert_awaited_once()


def test_build_theme_context_includes_industry_and_facts():
    result = rank.RankResult(
        "join",
        "2026-07-03",
        [
            rank.RankItem("2330", "台積電", "半導體業", 100.0, ["外資買超 2,500 張"]),
            rank.RankItem("2454", "聯發科", "半導體業", 90.0, ["外資買超 1,200 張"]),
        ],
    )

    context = rank.build_theme_context(result, "外資+投信同步買超")

    assert "外資+投信同步買超" in context
    assert "2026-07-03" in context
    assert "【2330 台積電】產業別：半導體業；外資買超 2,500 張" in context
    assert "【2454 聯發科】產業別：半導體業；外資買超 1,200 張" in context
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_rank.py -v -k "run_rank or build_theme_context"`
Expected: FAIL，`AttributeError: module 'services.rank' has no attribute 'run_rank'`

- [ ] **Step 3: 實作 `run_rank` 與 `build_theme_context`**

在 `services/rank.py` 的 `RankResult` dataclass 與 `_rank_cache` 宣告之後
（`_rank_join` 函式之前）加入：

```python
async def run_rank(rank_type: str) -> RankResult:
    """執行排行榜查詢 (帶當日快取)。rank_type ∈ {join, ratio, breakout}。"""
    today = date.today()
    cached = _rank_cache.get(rank_type)
    if cached and cached[0] == today:
        return cached[1]

    runner = {
        "join": _rank_join,
        "ratio": _rank_ratio,
        "breakout": _rank_breakout,
    }[rank_type]
    result = await runner()
    if result.items:
        _rank_cache[rank_type] = (today, result)
    return result


def build_theme_context(result: RankResult, rank_label: str) -> str:
    """把排行榜結果打包成 Gemini 資金流向解析用的 Context Vector。"""
    lines = [
        f"排行榜類型：{rank_label}",
        f"數據基準日：{result.data_date}",
        f"前 {len(result.items)} 檔名單：",
    ]
    for idx, item in enumerate(result.items, 1):
        lines.append(
            f"{idx}. 【{item.ticker} {item.name}】產業別：{item.industry}；"
            + "；".join(item.facts)
        )
    return "\n".join(lines)
```

注意：因為 `run_rank` 是在檔案中段插入，且函式內部的 dispatch dict 參照
`_rank_join`/`_rank_ratio`/`_rank_breakout` 是在函式**呼叫當下**才查找模組
全域變數，Python 允許這些名稱在檔案中定義於 `run_rank` 之後（後面任務已
實作完畢），不會造成 `NameError`。

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_rank.py -v`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add services/rank.py tests/services/test_rank.py
git commit -m "feat: add run_rank daily cache dispatcher and Gemini context builder"
```

---

## Task 10: `services/gemini_ai.py` — 資金流向題材解析

新增 Gemini 系統 Prompt 與 `analyze_theme()`，供排行榜 Embed 下方按鈕使用。
遵循既有 `analyze`/`pick_three` 的失敗回傳 `⚠️` 慣例。

**Files:**
- Modify: `services/gemini_ai.py`
- Test: `tests/services/test_gemini_ai.py` (new)

- [ ] **Step 1: 寫失敗測試**

Create `tests/services/test_gemini_ai.py`:

```python
from unittest.mock import AsyncMock, MagicMock, patch

from services import gemini_ai


async def test_analyze_theme_returns_gemini_text():
    fake_response = MagicMock()
    fake_response.text = "資金集體湧入半導體族群。"
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(return_value=fake_response)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("排行榜內容...")

    assert result == "資金集體湧入半導體族群。"


async def test_analyze_theme_returns_warning_on_exception():
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=RuntimeError("boom"))

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("排行榜內容...")

    assert result.startswith("⚠️")
```

- [ ] **Step 2: 執行測試確認失敗**

Run: `pytest tests/services/test_gemini_ai.py -v`
Expected: FAIL，`AttributeError: module 'services.gemini_ai' has no attribute 'analyze_theme'`

- [ ] **Step 3: 實作 `THEME_SYSTEM_PROMPT` 與 `analyze_theme`**

在 `services/gemini_ai.py` 的 `FILTER_SYSTEM_PROMPT` 定義之後加入：

```python
THEME_SYSTEM_PROMPT = (
    "你是一位頂尖的產業趨勢分析師。使用者會提供一份台股排行榜前十名清單，"
    "內含每一檔的代號、名稱、產業別與關鍵數據。"
    "請找出這十檔股票的共同產業族群性或概念題材，"
    "一句話點出當前市場資金正在集體湧入哪個主流題材，"
    "並簡短說明支撐這個推論的 2-3 個具體證據（引用清單中的個股與數據）。"
    "嚴禁虛構清單以外的資訊。全文控制在 400 字以內。"
)
```

在 `pick_three` 函式之後加入：

```python
async def analyze_theme(context: str) -> str:
    """資金流向題材解析：找出排行榜十檔個股的共同產業族群性 (模組 F 按鈕用)。"""
    try:
        response = await _get_client().aio.models.generate_content(
            model=config.GEMINI_MODEL,
            contents=context,
            config=types.GenerateContentConfig(
                system_instruction=THEME_SYSTEM_PROMPT,
                temperature=0.4,
            ),
        )
        text = (response.text or "").strip()
        return text or "⚠️ Gemini 回傳空白內容，請稍後再試。"
    except Exception:
        logger.exception("Gemini 資金流向解析呼叫失敗")
        return "⚠️ AI 主題分析引擎暫時無法回應，請稍後再試。"
```

- [ ] **Step 4: 執行測試確認通過**

Run: `pytest tests/services/test_gemini_ai.py -v`
Expected: `2 passed`

- [ ] **Step 5: Commit**

```bash
git add services/gemini_ai.py tests/services/test_gemini_ai.py
git commit -m "feat: add analyze_theme for cross-stock sector clustering analysis"
```

---

## Task 11: `cogs/rank.py` — 排行 Embed 建構 + 三個 Slash Commands

**Files:**
- Create: `cogs/rank.py`
- Modify: `bot.py`

- [ ] **Step 1: 建立 `cogs/rank.py`**

```python
"""模組 F：券商級籌碼深度排行 (/rank_join /rank_ratio /rank_breakout)。

流程：全市場籌碼排行 (services/rank) → 前 10 檔 Embed →
     附上「🤖 Gemini 資金流向解析」按鈕，點擊後打包 Context 交給 Gemini
     找出十檔個股的共同產業族群性。
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import gemini_ai, rank

logger = logging.getLogger(__name__)

RANK_META = {
    "join": (
        "🐂 外資+投信同步買超 Top 10",
        "外資與投信今日同步買超，依合計買超金額排序（金額以今日收盤價估算）",
        discord.Color.red(),
    ),
    "ratio": (
        "🔒 外資持股比例增幅 Top 10",
        "市值 < 100 億中小型股，依外資持股比例較前一交易日增幅排序"
        "（TWSE 僅公開外資持股比例，非三大法人合計）",
        discord.Color.blue(),
    ),
    "breakout": (
        "🚀 帶量突破 Top 10",
        "今日漲幅 > 3% 且成交量 > 5 日均量 3 倍，依量增倍數排序",
        discord.Color.orange(),
    ),
}

FOOTER_TEXT = "TWSE 官方數據 · 量化籌碼排行 · 僅供研究參考，非投資建議"


def _build_embed(rank_type: str, result: rank.RankResult) -> discord.Embed:
    label, rule, color = RANK_META[rank_type]
    if not result.items:
        embed = discord.Embed(
            title=label,
            description=f"（{rule}）\n\n今日全市場沒有任何標的通過篩選條件。",
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    embed = discord.Embed(title=label, description=f"（{rule}）", color=color)
    for idx, item in enumerate(result.items, 1):
        embed.add_field(
            name=f"{idx}. {item.ticker} {item.name}（{item.industry}）",
            value="\n".join(item.facts),
            inline=False,
        )
    embed.set_footer(text=f"{FOOTER_TEXT}｜數據基準日 {result.data_date}")
    return embed


class RankThemeView(discord.ui.View):
    """排行榜下方的「Gemini 資金流向解析」按鈕；一般 View 而非跨重啟持久化
    的 DynamicItem — 排行資料本身是當日快照，沒有跨重啟互動需求。
    """

    def __init__(self, rank_label: str, context: str) -> None:
        super().__init__(timeout=600)
        self.rank_label = rank_label
        self.context = context

    @discord.ui.button(label="🤖 Gemini 資金流向解析", style=discord.ButtonStyle.success)
    async def analyze(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(thinking=True)
        analysis = await gemini_ai.analyze_theme(self.context)
        embed = discord.Embed(
            title=f"🤖 資金流向解析｜{self.rank_label}",
            description=analysis[:4000],
            color=discord.Color.gold(),
        )
        embed.set_footer(text="Gemini AI · 產業族群性解析 · 僅供研究參考")
        await interaction.followup.send(embed=embed)


class RankCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _run(self, interaction: discord.Interaction, rank_type: str) -> None:
        await interaction.response.defer(thinking=True)
        result = await rank.run_rank(rank_type)
        embed = _build_embed(rank_type, result)
        if not result.items:
            await interaction.followup.send(embed=embed)
            return
        label = RANK_META[rank_type][0]
        context = rank.build_theme_context(result, label)
        view = RankThemeView(label, context)
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="rank_join", description="外資+投信今日同步買超排行 Top 10")
    async def rank_join(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "join")

    @app_commands.command(name="rank_ratio", description="外資持股比例日增幅排行 Top 10（中小型股）")
    async def rank_ratio(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "ratio")

    @app_commands.command(name="rank_breakout", description="帶量突破排行 Top 10（量增 3 倍 + 漲幅 3%）")
    async def rank_breakout(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "breakout")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RankCog(bot))
```

- [ ] **Step 2: 註冊新 Cog**

Modify `bot.py:25`：

```python
COGS = ["cogs.alerts", "cogs.daily_report", "cogs.ai_analysis", "cogs.screener", "cogs.rank"]
```

- [ ] **Step 3: 語法檢查（無 Discord Token 也能確認可以 import）**

Run: `python -c "import cogs.rank"`
Expected: 無錯誤輸出（正常結束，exit code 0）

- [ ] **Step 4: Commit**

```bash
git add cogs/rank.py bot.py
git commit -m "feat: add /rank_join /rank_ratio /rank_breakout slash commands"
```

---

## Task 12: 手動端對端驗證

`cogs/rank.py` 涉及真實 Discord Interaction 物件與 Gateway 連線，本專案目前
沒有任何 cog 層級的自動化測試先例（`discord.Interaction` 完整 mock 的成本
遠高於效益），此任務採手動驗證，比照專案既有慣例（`/filter` 等命令同樣
只靠手動跑一次 Discord 確認）。

**Files:** 無程式碼異動，僅驗證。

- [ ] **Step 1: 執行完整測試套件確認前面所有任務綠燈**

Run: `pytest -v`
Expected: 全部 PASS，無 FAIL/ERROR

- [ ] **Step 2: 啟動 Bot**

確認 `.env` 已設定 `DISCORD_TOKEN`、`FINMIND_API_KEY`、`GEMINI_API_KEY`。

Run: `python bot.py`
Expected: log 顯示「已同步 N 個 Slash Commands」且 N 包含新增的 3 個命令，
「已登入 Discord」訊息正常出現。

- [ ] **Step 3: 在測試 Discord 頻道逐一驗證三個命令**

- `/rank_join`：確認 Embed 顯示外資+投信同步買超排行，張數/金額數字合理，
  按鈕「🤖 Gemini 資金流向解析」存在。
- `/rank_ratio`：確認 Embed 標題/說明文字為「外資持股比例」而非「三大法人」，
  排行皆為中小型股。
- `/rank_breakout`：確認 Embed 顯示的個股皆為今日上漲且帶量。
- 對任一結果點擊「🤖 Gemini 資金流向解析」按鈕，確認跳出 Gemini 分析
  Embed，內容有引用清單中的個股與數據，且在 400 字以內。
- 同一天內重複執行同一個命令，確認回應速度明顯變快（走快取，log 不應
  再出現對應的 TWSE/FinMind 請求紀錄）。

- [ ] **Step 4: 確認錯誤情境**

暫時中斷網路或使用假的 `GEMINI_API_KEY` 驗證按鈕點擊會回傳 `⚠️` 開頭的
訊息而不是讓 Bot 崩潰或無回應。

---

## Self-Review Notes

- **Spec coverage**：`/rank_join`（Task 6）、`/rank_ratio`（Task 7）、
  `/rank_breakout`（Task 8）、當日快取與 dispatch（Task 9）、Gemini 按鈕與
  Prompt（Task 10–11）、`get_universe` 共用重構（Task 5）、pytest 基礎設施
  （Task 1）皆對應到規格書章節，無遺漏。
- **Placeholder scan**：已移除所有 "TBD"/"類似 Task N" 字樣，每個 Step 都
  附完整程式碼。
- **Type consistency**：`RankItem`/`RankResult` 欄位名稱（`ticker`, `name`,
  `industry`, `score`, `facts`, `rank_type`, `data_date`, `items`）在
  Task 6–9 全程一致；`get_universe()` 回傳型別 `dict[str, tuple[str, str]]`
  在 Task 5（定義）與 Task 6–8（`universe[ticker]` 解構為 `name, industry`）
  用法一致。
