# 夜間策略掃描（模組 H）＋ Phase 0 bug 修復 ＋ /help 實作計畫

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修復 4 個已診斷 bug，並實作模組 H（開盤日 21:00 全市場「法人鎖碼·窒息量築底」掃描，上市＋上櫃，頻道訂閱推播）與 `/help` 功能總覽。

**Architecture:** 沿用「cogs 指令層 / services 引擎層」分層。新增 `services/tpex.py`（上櫃法人日報）、`services/night_screener.py`（條件常數＋漏斗）、`cogs/night_scan.py`（訂閱＋排程）、`cogs/help_info.py`。漏斗：TWSE T86＋TPEx 法人 5 日合併 → 連買初篩（全市場、零 FinMind 消耗）→ 前 40 檔逐檔 FinMind 深度驗證（月營收 → MACD/KD/量縮）。

**Tech Stack:** Python 3.13（`.venv\Scripts\python.exe`）、discord.py app_commands、SQLAlchemy async、APScheduler、pandas、aiohttp、pytest（asyncio auto）。

**環境注意（Windows）：**
- 一律用 `.venv\Scripts\python.exe`，裸 `python` 是沒裝依賴的 3.13。
- 測試指令：`.venv\Scripts\python.exe -m pytest -q`（PowerShell 沒有 `&&`，分開執行）。
- 印中文的腳本先 `$env:PYTHONIOENCODING='utf-8'`。
- spec：`docs/superpowers/specs/2026-07-12-night-scan-design.md`。

**實測過的外部事實（2026-07-12 驗證）：**
- TWSE `MI_QFIIS` 不帶 `selectType` 只回 8 檔（水泥類）；帶 `ALLBUT0999` 回全市場 1,349 檔。
- TPEx `https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date=2026/07/09&response=json`
  回 `{stat:"ok", tables:[{fields:[...24欄], data:[[...]]}]}`，921 列；**西元日期**格式 `YYYY/MM/DD`；
  非交易日 `stat:"ok"` 且 `data` 為空陣列。
  欄位佈局（fields 有重複名稱，解析用固定索引）：`row[0]`=代號、`row[1]`=名稱、
  `row[8..10]`=外資及陸資合計(買/賣/買賣超)、`row[11..13]`=投信(買/賣/買賣超)，單位＝股。

---

## Task 0: 建立 feature branch

**Files:** 無

- [ ] **Step 1: 確認乾淨並開分支**

```powershell
git status -s
git checkout -b feature/night-scan
```

Expected: 無未提交變更；切到新分支。

---

## Phase 0：已診斷 bug 修復

### Task 1: `fetch_qfiis` 補 `selectType`（/rank_ratio 只掃到 8 檔水泥股的根因）

**Files:**
- Modify: `services/twse.py:205-207`（`fetch_qfiis` 的 params）
- Test: `tests/services/test_twse.py`（附加）

- [ ] **Step 1: 寫失敗測試**（附加到 `tests/services/test_twse.py` 檔尾；若檔頭缺 `from datetime import date` 或 `from services import twse` 先補）

```python
async def test_fetch_qfiis_requests_full_market_select_type(monkeypatch):
    # 迴歸保護：MI_QFIIS 不帶 selectType 時證交所只回單一產業分類 (實測 8 檔水泥股)，
    # 必須帶 ALLBUT0999 才是全市場快照
    captured = {}

    async def fake_get_json(url, params=None):
        captured["url"] = url
        captured["params"] = params or {}
        return None

    monkeypatch.setattr(twse, "_get_json", fake_get_json)

    df = await twse.fetch_qfiis(date(2026, 7, 9))

    assert df.empty
    assert captured["params"]["selectType"] == "ALLBUT0999"
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_twse.py -q -k select_type`
Expected: FAIL，`KeyError: 'selectType'`

- [ ] **Step 3: 修改 `services/twse.py` 的 `fetch_qfiis`**（現為 205-207 行的 params dict）

```python
    payload = await _get_json(
        f"{RWD_BASE}/fund/MI_QFIIS",
        params={
            "date": day.strftime("%Y%m%d"),
            # 不帶 selectType 時 TWSE 只回第一個產業分類 (約 8 檔水泥股)，
            # 必須明確要求全市場 (不含權證)，比照 fetch_t86
            "selectType": "ALLBUT0999",
            "response": "json",
        },
    )
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_twse.py -q`
Expected: 全數 PASS

- [ ] **Step 5: Commit**

```powershell
git add services/twse.py tests/services/test_twse.py
git commit -m "fix: MI_QFIIS missing selectType returned only 8 cement stocks"
```

### Task 2: `_rank_breakout` 整批日期不一致時回報數據源異常

**Files:**
- Modify: `services/rank.py:192-249`（`_rank_breakout`）
- Test: `tests/services/test_rank.py`（附加）

- [ ] **Step 1: 寫兩個失敗測試**（附加到 `tests/services/test_rank.py` 檔尾；該檔已有 `AsyncMock`、`pd`、`rank`、`_universe()`）

```python
async def test_rank_breakout_reports_anomaly_when_candidates_date_mismatch(monkeypatch):
    # 台股 13:30 收盤後 FinMind 先有當日日K、TWSE 快照 15:30 才換版：
    # 這段窗口所有候選都會日期不一致，必須回報數據源異常而非「零檔通過」
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    day_all = pd.DataFrame(
        [
            {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 1_000_000, "date": "2026-07-09"},
            {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 4.0, "volume": 1_000_000, "date": "2026-07-09"},
        ]
    )
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=day_all))
    stale_price = pd.DataFrame(
        {
            "date": [f"2026-06-{d:02d}" for d in range(20, 27)],  # 最新 06-26 ≠ 快照 07-09
            "volume": [1_000_000.0] * 7,
        }
    )
    monkeypatch.setattr(rank.finmind, "fetch_daily_price", AsyncMock(return_value=stale_price))

    result = await rank._rank_breakout()

    assert result.items == []
    assert result.data_date == ""  # 空字串 = 異常，run_rank 不快取、cog 顯示數據源異常


async def test_rank_breakout_keeps_date_when_zero_pass_is_genuine(monkeypatch):
    # 日期一致但量比不足 → 真的零檔通過，data_date 必須保留
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    day_all = pd.DataFrame(
        [{"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 1_000_000, "date": "2026-07-09"}]
    )
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=day_all))
    fresh_price = pd.DataFrame(
        {
            "date": ["2026-07-02", "2026-07-03", "2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09"],
            "volume": [1_000_000.0] * 6,  # 量比 = 1，不過 3 倍門檻
        }
    )
    monkeypatch.setattr(rank.finmind, "fetch_daily_price", AsyncMock(return_value=fresh_price))

    result = await rank._rank_breakout()

    assert result.items == []
    assert result.data_date == "2026-07-09"
```

- [ ] **Step 2: 跑測試確認第一個失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_rank.py -q -k breakout`
Expected: `anomaly` 那支 FAIL（`assert '' == '2026-07-09'` 之類）；`genuine` 那支 PASS

- [ ] **Step 3: 修改 `services/rank.py` 的 `_rank_breakout`**。在 `sem = asyncio.Semaphore(CONCURRENCY)` 之後加計數器、`check` 內日期不一致處累加、回傳前判斷：

```python
    sem = asyncio.Semaphore(CONCURRENCY)
    date_mismatch = 0

    async def check(row: pd.Series) -> RankItem | None:
        nonlocal date_mismatch
        ticker = str(row["stock_id"])
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=15)
        if price.empty or len(price) < 6:
            return None
        price = price.sort_values("date").reset_index(drop=True)
        if str(price["date"].iloc[-1]) != data_date:
            # FinMind 資料落後 TWSE 一天時，「前 5 日」視窗會悄悄偏移，
            # 算出的均量基準就不是真正的今日對比，寧可跳過也不要給錯誤訊號。
            date_mismatch += 1
            return None
```

（`check` 其餘內容不動。）函式結尾把原本的 `return RankResult("breakout", data_date, items[:MAX_ITEMS])` 改為：

```python
    # 過半候選因 FinMind/TWSE 日期不一致被跳過 (常見於 13:30 收盤後至
    # 15:30 快照換版前的窗口)：屬數據源時間差而非「無標的通過」。
    # spec 寫「整批」，用過半門檻是要涵蓋混合失敗 (少數檔另因歷史不足被跳過)。
    shortlist_size = len(shortlist)
    if not items and shortlist_size and date_mismatch >= (shortlist_size + 1) // 2:
        logger.warning(
            "rank_breakout %d/%d 檔候選因日期不一致跳過，回報數據源異常",
            date_mismatch, shortlist_size,
        )
        return RankResult("breakout", "", [])
    return RankResult("breakout", data_date, items[:MAX_ITEMS])
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_rank.py -q`
Expected: 全數 PASS

- [ ] **Step 5: Commit**

```powershell
git add services/rank.py tests/services/test_rank.py
git commit -m "fix: rank_breakout reports data anomaly when candidates skipped by date mismatch"
```

### Task 3: `/推薦` 全 unsupported 時短路（不跑全市場、不燒決選）

**Files:**
- Modify: `cogs/recommend.py:94-102`（parse_query 之後）
- Test: `tests/cogs/test_recommend_cog.py`（附加）

- [ ] **Step 1: 寫失敗測試**（附加到 `tests/cogs/test_recommend_cog.py`；檔頭補 `from types import SimpleNamespace` 與 `from unittest.mock import AsyncMock`）

```python
def _fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


async def test_recommend_short_circuits_when_all_conditions_unsupported(monkeypatch):
    # 翻譯 schema 強制回傳合法排序因子，「整句超出範圍」會以空 filters + 非空
    # unsupported 通過驗證；此時跑全市場等於無條件掃描，必須短路
    raw = {
        "filters": [],
        "sort": {"factor": "close", "direction": "desc"},
        "interpretation": "此工具無法查詢即時台指期貨價格",
        "unsupported": ["查詢即時台指期貨價格：超出選股條件翻譯器範圍"],
    }
    monkeypatch.setattr(
        recommend.gemini_ai, "translate_screen_query", AsyncMock(return_value=raw)
    )
    execute_mock = AsyncMock()
    monkeypatch.setattr(recommend.nl_screener, "execute", execute_mock)
    pick_mock = AsyncMock()
    monkeypatch.setattr(recommend.gemini_ai, "pick_top", pick_mock)

    interaction = _fake_interaction()
    cog = recommend.RecommendCog(bot=None)
    await recommend.RecommendCog.recommend.callback(cog, interaction, "查即時台指期報價", 5)

    execute_mock.assert_not_awaited()
    pick_mock.assert_not_awaited()
    message = interaction.followup.send.await_args.args[0]
    assert "條件無法對應" in message
    assert "台指期" in message
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_recommend_cog.py -q -k short_circuits`
Expected: FAIL（`execute_mock.assert_not_awaited` 觸發 AssertionError）

- [ ] **Step 3: 修改 `cogs/recommend.py`**。在 `except nl_screener.QueryParseError` 區塊之後、`outcome = await nl_screener.execute(query)` 之前插入：

```python
        if not query.filters and query.unsupported:
            # 整句都翻不成可用因子：空 filters 掃全市場等於無條件掃描，
            # 徒燒數據源與 Gemini Pro 決選額度，直接回覆「條件無法對應」
            await interaction.followup.send(
                _no_match_message("所有條件都沒有對應的公開數據", query.unsupported)
            )
            return
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_recommend_cog.py -q`
Expected: 全數 PASS

- [ ] **Step 5: Commit**

```powershell
git add cogs/recommend.py tests/cogs/test_recommend_cog.py
git commit -m "fix: /tuijian short-circuits when every condition is unsupported"
```

### Task 4: `/推薦` 決選失敗（⚠️）不得包進成功 Embed

**Files:**
- Modify: `cogs/recommend.py:118-120`
- Test: `tests/cogs/test_recommend_cog.py`（附加）

- [ ] **Step 1: 寫失敗測試**（附加；`ScreenOutcome`/`Candidate` 該檔已 import）

```python
async def test_recommend_sends_error_text_when_pick_top_fails(monkeypatch):
    raw = {
        "filters": [{"factor": "per", "op": "<", "value": "12"}],
        "sort": {"factor": "dividend_yield", "direction": "desc"},
        "interpretation": "本益比低於 12 倍，依殖利率排序",
        "unsupported": [],
    }
    monkeypatch.setattr(
        recommend.gemini_ai, "translate_screen_query", AsyncMock(return_value=raw)
    )
    monkeypatch.setattr(recommend.nl_screener, "execute", AsyncMock(return_value=_outcome()))
    monkeypatch.setattr(
        recommend.gemini_ai,
        "pick_top",
        AsyncMock(return_value="⚠️ AI 決選引擎暫時無法回應，請稍後再試。"),
    )

    interaction = _fake_interaction()
    cog = recommend.RecommendCog(bot=None)
    await recommend.RecommendCog.recommend.callback(cog, interaction, "便宜又會配息", 5)

    call = interaction.followup.send.await_args
    assert "embed" not in call.kwargs  # 失敗不得包進成功樣式的結果 Embed
    assert call.args[0].startswith("⚠️")
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_recommend_cog.py -q -k pick_top_fails`
Expected: FAIL（`'embed' not in call.kwargs` 觸發）

- [ ] **Step 3: 修改 `cogs/recommend.py`** 結尾兩行改為：

```python
        context = nl_screener.build_context(query, outcome)
        analysis = await gemini_ai.pick_top(context, min(檔數, len(outcome.candidates)))
        if analysis.startswith("⚠️"):
            # 慣例：⚠️ 開頭 = 可重試錯誤 (services/gemini_ai)，不得混進結果 Embed
            await interaction.followup.send(
                f"{analysis}\n（量化篩選已完成，{outcome.passed} 檔通過；"
                "重新執行相同條件即可再次決選。）"
            )
            return
        await interaction.followup.send(embed=build_result_embed(query, outcome, analysis))
```

- [ ] **Step 4: 跑全套測試**

Run: `.venv\Scripts\python.exe -m pytest -q`
Expected: 全數 PASS（原 80 + 新增 5 支）

- [ ] **Step 5: Commit**

```powershell
git add cogs/recommend.py tests/cogs/test_recommend_cog.py
git commit -m "fix: /tuijian surfaces pick_top failure as error text, not embed"
```

---

## Phase 1：模組 H 夜間策略掃描

### Task 5: `indicators.macd_series`

**Files:**
- Modify: `services/indicators.py`（檔尾附加）
- Test: `tests/services/test_indicators.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/services/test_indicators.py`）

```python
import pandas as pd
import pytest

from services import indicators


def test_macd_series_matches_hand_computed_values():
    # 手算驗證 (fast=2 → α=2/3, slow=3 → α=1/2, signal=2 → α=2/3)：
    # ema2 = 10, 10.6667, 11.5556, 12.5185；ema3 = 10, 10.5, 11.25, 12.125
    # dif  = 0, 0.16667, 0.30556, 0.39352
    # macd = 0, 0.11111, 0.24074, 0.34259；osc = dif - macd
    closes = pd.Series([10.0, 11.0, 12.0, 13.0])
    out = indicators.macd_series(closes, fast=2, slow=3, signal=2)
    assert out["dif"].iloc[-1] == pytest.approx(0.39352, abs=1e-4)
    assert out["macd"].iloc[-1] == pytest.approx(0.34259, abs=1e-4)
    assert out["osc"].iloc[-1] == pytest.approx(0.05093, abs=1e-4)


def test_macd_series_zero_for_constant_prices():
    out = indicators.macd_series(pd.Series([100.0] * 40))
    assert (out["osc"].abs() < 1e-9).all()
    assert (out["dif"].abs() < 1e-9).all()


def test_macd_series_empty_input_returns_empty_frame():
    out = indicators.macd_series(pd.Series([], dtype=float))
    assert out.empty
    assert list(out.columns) == ["dif", "macd", "osc"]
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_indicators.py -q`
Expected: FAIL，`AttributeError: ... has no attribute 'macd_series'`

- [ ] **Step 3: 在 `services/indicators.py` 檔尾實作**（並在檔頭 docstring 的公式清單補一行 `MACD: DIF = EMA_12 - EMA_26；MACD = EMA_9(DIF)；OSC = DIF - MACD`）

```python
def macd_series(
    closes: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> pd.DataFrame:
    """MACD 指標序列：DIF = EMA(fast) − EMA(slow)；MACD(訊號線) = DIF 的
    EMA(signal)；OSC(柱狀體) = DIF − MACD。OSC < 0 即「綠柱」。

    回傳含 dif / macd / osc 三欄的 DataFrame，索引與 closes 對齊。
    """
    if closes.empty:
        return pd.DataFrame(columns=["dif", "macd", "osc"])
    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    dif = ema_fast - ema_slow
    macd = dif.ewm(span=signal, adjust=False).mean()
    return pd.DataFrame({"dif": dif, "macd": macd, "osc": dif - macd})
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_indicators.py -q`
Expected: 3 passed

- [ ] **Step 5: Commit**

```powershell
git add services/indicators.py tests/services/test_indicators.py
git commit -m "feat: add MACD (DIF/signal/OSC) to indicators"
```

### Task 6: `services/tpex.py` 上櫃法人日報

**Files:**
- Create: `services/tpex.py`
- Test: `tests/services/test_tpex.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/services/test_tpex.py`）

```python
from datetime import date

from services import tpex

_FIELDS = (
    ["代號", "名稱"]
    + ["買進股數", "賣出股數", "買賣超股數"] * 7
    + ["三大法人買賣超股數合計"]
)


def _payload(rows):
    return {
        "stat": "ok",
        "date": "1150709",
        "tables": [{"title": "三大法人買賣明細資訊", "fields": _FIELDS, "data": rows}],
    }


def _row_3081():
    # row[8..10]=外資及陸資合計、row[11..13]=投信 (單位: 股)
    return [
        "3081", "聯亞",
        "0", "0", "0",              # 外資及陸資(不含外資自營商)
        "0", "0", "0",              # 外資自營商
        "2,000", "1,000", "1,000",  # 外資及陸資合計 → foreign_net
        "500", "100", "400",        # 投信 → trust_net
        "0", "0", "0",              # 自營商(自行買賣)
        "0", "0", "0",              # 自營商(避險)
        "0", "0", "0",              # 自營商合計
        "1,400",
    ]


async def test_fetch_inst_parses_foreign_and_trust_net(monkeypatch):
    async def fake_get_json(url, params=None):
        assert params["date"] == "2026/07/09"  # 西元格式，實測 2026-07-12 確認
        assert params["sect"] == "EW"
        return _payload([_row_3081()])

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)

    df = await tpex.fetch_inst(date(2026, 7, 9))

    assert len(df) == 1
    row = df.iloc[0]
    assert row["stock_id"] == "3081"
    assert row["foreign_net"] == 1000.0
    assert row["trust_net"] == 400.0


async def test_fetch_inst_empty_on_non_trading_day(monkeypatch):
    async def fake_get_json(url, params=None):
        return _payload([])  # 非交易日: stat ok 但 data 空 (實測行為)

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)
    df = await tpex.fetch_inst(date(2026, 7, 10))
    assert df.empty


async def test_fetch_inst_empty_when_fields_change(monkeypatch):
    async def fake_get_json(url, params=None):
        payload = _payload([_row_3081()])
        payload["tables"][0]["fields"] = ["代號", "名稱", "怪欄位"]
        return payload

    monkeypatch.setattr(tpex, "_get_json", fake_get_json)
    df = await tpex.fetch_inst(date(2026, 7, 9))
    assert df.empty  # 欄位結構變更寧可空表，也不要用錯位索引產生錯數據
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_tpex.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.tpex'`（收集階段）

- [ ] **Step 3: 建立 `services/tpex.py`**

```python
"""櫃買中心 (TPEx) 官方數據異步客戶端 — 上櫃三大法人買賣超日報。

模組 H (夜間策略掃描) 的上櫃覆蓋來源。介面對齊 services/twse 的 T86 慣例：
`fetch_inst_days(need)` 回傳 (ISO 日期, DataFrame) 清單、最新在前，
DataFrame 欄位為 stock_id / foreign_net / trust_net (單位: 股)。

端點 (2026-07-12 實測)：
  https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade
  ?type=Daily&sect=EW&date=YYYY/MM/DD&response=json   (西元日期)
回傳 tables[0].fields 有 24 欄且名稱重複 (買進/賣出/買賣超 × 7 組法人)，
解析採固定索引：row[8..10]=外資及陸資合計、row[11..13]=投信；
非交易日 stat 仍為 "ok" 但 data 為空陣列。
HTTP 層與數字/退避慣例直接沿用 twse (nl_screener 引用 screener 私有函式的
既有跨模組慣例)。
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from services import twse
from services.twse import _get_json, _to_num

logger = logging.getLogger(__name__)

WWW_BASE = "https://www.tpex.org.tw/www/zh-tw"

_FIELDS_MIN = 24
_IDX_CODE = 0
_IDX_FOREIGN_NET = 10  # 外資及陸資合計 — 買賣超股數
_IDX_TRUST_NET = 13    # 投信 — 買賣超股數


async def fetch_inst(day: date) -> pd.DataFrame:
    """指定交易日的全市場 (上櫃) 三大法人買賣超日報。

    回傳欄位：stock_id / foreign_net / trust_net (單位：股)；
    非交易日或結構異常回傳空表。
    """
    payload = await _get_json(
        f"{WWW_BASE}/insti/dailyTrade",
        params={
            "type": "Daily",
            "sect": "EW",  # 全部上櫃證券 (不含權證)
            "date": day.strftime("%Y/%m/%d"),
            "response": "json",
        },
    )
    if not payload:
        return pd.DataFrame()
    tables = payload.get("tables") or []
    if not tables:
        return pd.DataFrame()
    table = tables[0]
    fields = table.get("fields") or []
    if len(fields) < _FIELDS_MIN or fields[_IDX_CODE] != "代號":
        logger.error("TPEx 三大法人日報欄位結構變更，實際欄位：%s", fields)
        return pd.DataFrame()

    rows = []
    for row in table.get("data") or []:
        if len(row) < _FIELDS_MIN:
            continue
        foreign_net = _to_num(row[_IDX_FOREIGN_NET])
        trust_net = _to_num(row[_IDX_TRUST_NET])
        if foreign_net is None or trust_net is None:
            continue
        rows.append(
            {
                "stock_id": str(row[_IDX_CODE]).strip(),
                "foreign_net": foreign_net,
                "trust_net": trust_net,
            }
        )
    return pd.DataFrame(rows)


async def fetch_inst_days(need: int, max_back: int = 20) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的上櫃法人日報 (最新在前)。"""
    return await twse._collect_days(fetch_inst, need, max_back)
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_tpex.py -q`
Expected: 3 passed

- [ ] **Step 5: 用真實數據冒煙驗證一次**（一次性腳本，不留檔）

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, '.'); from datetime import date; from services import tpex; df = asyncio.run(tpex.fetch_inst(date(2026, 7, 9))); print(len(df), df.head(3).to_dict('records'))"
```

Expected: 900 檔上下，且 foreign_net/trust_net 為數字。

- [ ] **Step 6: Commit**

```powershell
git add services/tpex.py tests/services/test_tpex.py
git commit -m "feat: TPEx institutional daily trading client (module H)"
```

### Task 7: `NightScanSub` 資料表

**Files:**
- Modify: `db/models.py`（檔尾附加）
- Test: `tests/db/test_models.py`（新建，含 `tests/db/__init__.py` 若 pytest 收集需要——本 repo 其他 tests 子資料夾無 `__init__.py`，不用建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/db/test_models.py`）

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.models import Base, NightScanSub


async def test_night_scan_sub_roundtrip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add(NightScanSub(channel_id=123, guild_id=456))
        await session.commit()

    async with factory() as session:
        row = await session.get(NightScanSub, 123)

    assert row is not None
    assert row.guild_id == 456
    assert row.created_at is not None
    await engine.dispose()
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/db/test_models.py -q`
Expected: FAIL，`ImportError: cannot import name 'NightScanSub'`

- [ ] **Step 3: 在 `db/models.py` 檔尾附加**

```python
class NightScanSub(Base):
    """夜間策略掃描 (模組 H) 的推播頻道訂閱：channel 級、冪等。"""

    __tablename__ = "night_scan_subs"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
```

（`BigInteger` / `DateTime` / `func` / `datetime` 該檔已 import，無需增加。）

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/db/test_models.py -q`
Expected: 1 passed

- [ ] **Step 5: Commit**

```powershell
git add db/models.py tests/db/test_models.py
git commit -m "feat: night_scan_subs subscription table (module H)"
```

### Task 8: `night_screener` 純函式（常數、合併、連買表、營收/技術面判定）

**Files:**
- Create: `services/night_screener.py`
- Test: `tests/services/test_night_screener.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/services/test_night_screener.py`）

```python
import pandas as pd

from services import night_screener


# ── _merge_days ──────────────────────────────────────────────

def _day(date_str, rows):
    return (date_str, pd.DataFrame(rows))


def test_merge_days_concats_when_dates_align():
    twse_days = [_day("2026-07-09", [{"stock_id": "2330", "foreign_net": 1, "trust_net": 1}])]
    tpex_days = [_day("2026-07-09", [{"stock_id": "3081", "foreign_net": 2, "trust_net": 2}])]
    merged = night_screener._merge_days(twse_days, tpex_days)
    assert merged is not None
    assert merged[0][0] == "2026-07-09"
    assert sorted(merged[0][1]["stock_id"]) == ["2330", "3081"]


def test_merge_days_returns_none_on_date_mismatch():
    twse_days = [_day("2026-07-09", [{"stock_id": "2330", "foreign_net": 1, "trust_net": 1}])]
    tpex_days = [_day("2026-07-08", [{"stock_id": "3081", "foreign_net": 2, "trust_net": 2}])]
    assert night_screener._merge_days(twse_days, tpex_days) is None


# ── _streak_table ────────────────────────────────────────────

def test_streak_table_counts_consecutive_positive_days_from_latest():
    index = pd.Index(["2330", "3081"])
    # 最新在前：2330 投信第 4 天 (往回數) 賣超 → trust_streak=3；外資全正 → 5
    #           3081 投信全正 → 5；外資最新一天賣超 → 0
    flows = [
        (1, 1, -1, 1),
        (1, 1, 1, 1),
        (1, 1, 1, 1),
        (1, -1, 1, 1),
        (1, 1, 1, 1),
    ]
    days = [
        (
            f"2026-07-{9 - i:02d}",
            pd.DataFrame(
                [
                    {"stock_id": "2330", "foreign_net": f30, "trust_net": t30},
                    {"stock_id": "3081", "foreign_net": f81, "trust_net": t81},
                ]
            ),
        )
        for i, (f30, t30, f81, t81) in enumerate(flows)
    ]
    table = night_screener._streak_table(days, index)
    assert table.loc["2330", "foreign_streak"] == 5
    assert table.loc["2330", "trust_streak"] == 3
    assert table.loc["3081", "trust_streak"] == 5
    assert table.loc["3081", "foreign_streak"] == 0
    # trust_net_3d = 最近 3 日投信買超合計
    assert table.loc["2330", "trust_net_3d"] == 3


# ── _revenue_ok ──────────────────────────────────────────────

def _rev(rows):
    return pd.DataFrame(rows, columns=["revenue_year", "revenue_month", "revenue"])


def test_revenue_ok_passes_yoy_over_20_and_positive_mom():
    ok, yoy, mom = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 130.0)])
    )
    assert ok is True
    assert round(yoy, 1) == 30.0
    assert round(mom, 1) == 30.0


def test_revenue_ok_fails_when_yoy_too_low():
    ok, yoy, _ = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 105.0)])
    )
    assert ok is False


def test_revenue_ok_fails_without_same_month_last_year():
    ok, _, _ = night_screener._revenue_ok(_rev([(2026, 5, 100.0), (2026, 6, 130.0)]))
    assert ok is False


# ── 技術面三判定 (以 monkeypatch 鎖定指標輸出，單測判定邏輯) ──

def test_macd_shrinking_requires_negative_and_rising_osc(monkeypatch):
    def fake(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-3.0, -2.0, -1.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", fake)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is True


def test_macd_shrinking_rejects_positive_or_expanding_osc(monkeypatch):
    def positive(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-3.0, -2.0, 0.5]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", positive)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is False

    def expanding(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-1.0, -2.0, -3.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", expanding)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is False


def test_kd_cross_ok_finds_low_level_cross_within_window(monkeypatch):
    def fake(df, period=9):
        return pd.DataFrame({"k": [10.0, 20.0, 30.0, 40.0], "d": [15.0, 18.0, 25.0, 35.0]})

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    assert night_screener._kd_cross_ok(pd.DataFrame({"x": range(4)})) is True


def test_kd_cross_ok_rejects_high_level_cross(monkeypatch):
    def fake(df, period=9):
        return pd.DataFrame(
            {"k": [60.0, 70.0, 80.0, 90.0], "d": [65.0, 68.0, 75.0, 85.0]}
        )  # 交叉日 D=68 > KD_CEILING

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    assert night_screener._kd_cross_ok(pd.DataFrame({"x": range(4)})) is False


def test_volume_dry_true_only_below_5d_average():
    dry, ratio = night_screener._volume_dry(
        pd.Series([100.0, 100.0, 100.0, 100.0, 100.0, 50.0])
    )
    assert dry is True
    assert round(ratio, 2) == 0.5

    wet, _ = night_screener._volume_dry(
        pd.Series([100.0, 100.0, 100.0, 100.0, 100.0, 150.0])
    )
    assert wet is False
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_night_screener.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.night_screener'`

- [ ] **Step 3: 建立 `services/night_screener.py`**（本 Task 先寫純函式與資料類，`execute()` 在 Task 9 補）

```python
"""模組 H：夜間策略掃描「法人鎖碼·窒息量築底」執行引擎。

spec: docs/superpowers/specs/2026-07-12-night-scan-design.md
漏斗：TWSE T86 + TPEx 上櫃法人 5 日合併 → 連買初篩 (全市場、零 FinMind 消耗)
     → 依投信連買強度取前 DEEP_CAP 檔 → FinMind 逐檔深度驗證
     (月營收 YoY/MoM → MACD 綠柱收斂 / KD 低檔金叉 / 窒息量)。

所有策略門檻集中在下方常數區，策略作者驗收後可直接調整。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import pandas as pd

from services import finmind, indicators, tpex, twse

logger = logging.getLogger(__name__)

# ── 策略門檻 (可調參數) ─────────────────────────────────────────
TRUST_STREAK = 3        # 投信連買天數門檻
FOREIGN_STREAK = 2      # 外資連買天數門檻 (與投信為 OR)
MACD_SHRINK_DAYS = 2    # OSC 綠柱連續縮短天數
KD_CROSS_WINDOW = 3     # KD 金叉須發生在最近 N 個交易日內
KD_CEILING = 55.0       # 金叉當日 D 值上限 (「低檔或中軸附近」)
VOL_DRY_RATIO = 1.0     # 今日量 < 前 5 日均量 × 此比率
REV_YOY_MIN = 20.0      # 最新月營收年增率下限 (%)
REV_MOM_MIN = 0.0       # 最新月營收月增率下限 (%)

# ── 額度與併發 ──────────────────────────────────────────────────
STREAK_WINDOW = 5       # 法人日報回溯視窗 (交易日)
DEEP_CAP = 40           # 進入 FinMind 深度驗證的上限 (免費額度硬約束)
CONCURRENCY = 3         # 個股級查詢併發閘門，與 screener.py 一致


@dataclass
class NightCandidate:
    ticker: str
    name: str
    industry: str
    market: str  # "上市" | "上櫃"
    facts: list[str] = field(default_factory=list)


@dataclass
class NightScanResult:
    data_date: str            # 空字串 = 數據源異常 (呼叫端須區分於 0 檔通過)
    streak_passed: int = 0    # 連買初篩通過檔數
    deep_checked: int = 0     # 實際進入深度驗證檔數 (≤ DEEP_CAP)
    revenue_passed: int = 0   # 通過營收關檔數
    skipped_mismatch: int = 0  # FinMind 日期不一致而跳過的檔數
    candidates: list[NightCandidate] = field(default_factory=list)


# ── 純函式層 ────────────────────────────────────────────────────


def _merge_days(
    twse_days: list[tuple[str, pd.DataFrame]],
    tpex_days: list[tuple[str, pd.DataFrame]],
) -> list[tuple[str, pd.DataFrame]] | None:
    """逐日合併上市/上櫃法人日報；任何一天日期錯位回 None (呼叫端視為異常)。"""
    merged: list[tuple[str, pd.DataFrame]] = []
    for (d1, f1), (d2, f2) in zip(twse_days, tpex_days):
        if d1 != d2:
            logger.warning("上市/上櫃法人日報日期錯位：%s vs %s", d1, d2)
            return None
        merged.append((d1, pd.concat([f1, f2], ignore_index=True)))
    return merged


def _streak_table(
    days: list[tuple[str, pd.DataFrame]], index: pd.Index
) -> pd.DataFrame:
    """對每檔計算外資/投信連買天數與近 3 日投信買超合計。days 最新在前。"""
    def series_of(col: str) -> list[pd.Series]:
        out = []
        for _, f in days:
            f = f.drop_duplicates("stock_id", keep="last")
            out.append(f.set_index(f["stock_id"].astype(str))[col])
        return out

    foreign = series_of("foreign_net")
    trust = series_of("trust_net")

    def streak(frames: list[pd.Series]) -> pd.Series:
        run = pd.Series(0, index=index, dtype=int)
        alive = pd.Series(True, index=index)
        for s in frames:
            positive = pd.to_numeric(s, errors="coerce").reindex(index).fillna(0) > 0
            alive &= positive
            run += alive.astype(int)
        return run

    trust_3d = pd.Series(0.0, index=index)
    for s in trust[:3]:
        trust_3d += pd.to_numeric(s, errors="coerce").reindex(index).fillna(0)

    return pd.DataFrame(
        {
            "foreign_streak": streak(foreign),
            "trust_streak": streak(trust),
            "trust_net_3d": trust_3d,
        }
    )


def _revenue_ok(rev: pd.DataFrame) -> tuple[bool, float | None, float | None]:
    """最新月營收 YoY > REV_YOY_MIN 且 MoM > REV_MOM_MIN。回 (是否通過, yoy, mom)。"""
    if rev.empty or "revenue" not in rev.columns or len(rev) < 2:
        return False, None, None
    rev = rev.sort_values(["revenue_year", "revenue_month"]).reset_index(drop=True)
    last = rev.iloc[-1]
    same_month = rev[
        (rev["revenue_year"] == last["revenue_year"] - 1)
        & (rev["revenue_month"] == last["revenue_month"])
    ]
    if same_month.empty:
        return False, None, None
    yoy_base = float(same_month["revenue"].iloc[0])
    prev = float(rev.iloc[-2]["revenue"])
    if yoy_base <= 0 or prev <= 0:
        return False, None, None
    yoy = (float(last["revenue"]) / yoy_base - 1) * 100
    mom = (float(last["revenue"]) / prev - 1) * 100
    return bool(yoy > REV_YOY_MIN and mom > REV_MOM_MIN), yoy, mom


def _macd_shrinking(closes: pd.Series) -> bool:
    """OSC < 0 且綠柱連續 MACD_SHRINK_DAYS 日縮短 (往 0 收斂)。"""
    osc = indicators.macd_series(closes)["osc"]
    if len(osc) < MACD_SHRINK_DAYS + 1:
        return False
    tail = osc.iloc[-(MACD_SHRINK_DAYS + 1):]
    if not (tail < 0).all():
        return False
    return bool((tail.diff().iloc[1:] > 0).all())


def _kd_cross_ok(price: pd.DataFrame) -> bool:
    """最近 KD_CROSS_WINDOW 日內發生金叉、交叉日 D ≤ KD_CEILING，且今日 K > D。"""
    kd = indicators.kd_series(price)
    k, d = kd["k"], kd["d"]
    if len(kd) < KD_CROSS_WINDOW + 1:
        return False
    if not float(k.iloc[-1]) > float(d.iloc[-1]):
        return False
    for i in range(len(kd) - KD_CROSS_WINDOW, len(kd)):
        crossed = float(k.iloc[i - 1]) < float(d.iloc[i - 1]) and float(k.iloc[i]) > float(d.iloc[i])
        if crossed and float(d.iloc[i]) <= KD_CEILING:
            return True
    return False


def _volume_dry(vols: pd.Series) -> tuple[bool, float | None]:
    """今日量 < 前 5 日均量 × VOL_DRY_RATIO。回 (是否窒息量, 量比)。"""
    if len(vols) < 6:
        return False, None
    avg5 = float(vols.iloc[-6:-1].mean())
    if avg5 <= 0:
        return False, None
    ratio = float(vols.iloc[-1]) / avg5
    return bool(ratio < VOL_DRY_RATIO), ratio


def _technical_verdict(price: pd.DataFrame, data_date: str) -> tuple[str, dict]:
    """技術面三條件綜合判定。

    回傳 ("pass", facts值) / ("fail", {}) / ("mismatch", {})；
    mismatch = FinMind 最新日 ≠ 法人日報基準日，數據視窗會偏移，寧可跳過。
    """
    if price.empty or len(price) < 60 or "close" not in price.columns:
        return "fail", {}
    price = price.sort_values("date").reset_index(drop=True)
    if str(price["date"].iloc[-1]) != data_date:
        return "mismatch", {}
    closes = price["close"].astype(float)
    vols = price["volume"].astype(float)

    dry, vol_ratio = _volume_dry(vols)
    if not dry or not _macd_shrinking(closes) or not _kd_cross_ok(price):
        return "fail", {}

    kd = indicators.kd_series(price)
    osc = indicators.macd_series(closes)["osc"]
    return "pass", {
        "close": float(closes.iloc[-1]),
        "vol_ratio": float(vol_ratio),
        "k": float(kd["k"].iloc[-1]),
        "d": float(kd["d"].iloc[-1]),
        "osc": float(osc.iloc[-1]),
        "osc_prev": float(osc.iloc[-2]),
    }
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_night_screener.py -q`
Expected: 全數 passed

- [ ] **Step 5: Commit**

```powershell
git add services/night_screener.py tests/services/test_night_screener.py
git commit -m "feat: night screener condition primitives (module H)"
```

### Task 9: `night_screener.execute()` 漏斗

**Files:**
- Modify: `services/night_screener.py`（檔尾附加）
- Test: `tests/services/test_night_screener.py`（附加）

- [ ] **Step 1: 寫失敗測試**（附加到 `tests/services/test_night_screener.py`；檔頭補 `from unittest.mock import AsyncMock`）

```python
# ── execute() 整合 ───────────────────────────────────────────

def _five_days(rows_fn):
    return [
        (f"2026-07-{9 - i:02d}", pd.DataFrame(rows_fn()))
        for i in range(5)
    ]


def _patch_sources(monkeypatch, *, universe, twse_rows, tpex_rows):
    monkeypatch.setattr(
        night_screener.twse, "get_universe", AsyncMock(return_value=universe)
    )
    monkeypatch.setattr(
        night_screener.twse, "fetch_t86_days", AsyncMock(return_value=_five_days(twse_rows))
    )
    monkeypatch.setattr(
        night_screener.tpex, "fetch_inst_days", AsyncMock(return_value=_five_days(tpex_rows))
    )


async def test_execute_full_funnel_pass(monkeypatch):
    universe = {"2330": ("台積電", "半導體業"), "3081": ("聯亞", "光電業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [{"stock_id": "2330", "foreign_net": 1000.0, "trust_net": 1000.0}],
        tpex_rows=lambda: [{"stock_id": "3081", "foreign_net": 1000.0, "trust_net": 2000.0}],
    )
    monkeypatch.setattr(
        night_screener.finmind,
        "fetch_month_revenue",
        AsyncMock(return_value=_rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 130.0)])),
    )
    monkeypatch.setattr(
        night_screener.finmind, "fetch_daily_price", AsyncMock(return_value=pd.DataFrame({"x": [1]}))
    )
    tech = {"close": 50.0, "vol_ratio": 0.6, "k": 42.0, "d": 40.0, "osc": -0.5, "osc_prev": -1.2}
    monkeypatch.setattr(
        night_screener, "_technical_verdict", lambda price, d: ("pass", tech)
    )

    result = await night_screener.execute()

    assert result.data_date == "2026-07-09"
    assert result.streak_passed == 2
    assert result.deep_checked == 2
    assert result.revenue_passed == 2
    assert len(result.candidates) == 2
    # 投信近 3 日買超較大的 3081 排前
    assert result.candidates[0].ticker == "3081"
    assert result.candidates[0].market == "上櫃"
    assert result.candidates[1].market == "上市"
    assert any("窒息量" in f for f in result.candidates[0].facts)


async def test_execute_anomaly_when_days_insufficient(monkeypatch):
    universe = {"2330": ("台積電", "半導體業")}
    monkeypatch.setattr(night_screener.twse, "get_universe", AsyncMock(return_value=universe))
    monkeypatch.setattr(night_screener.twse, "fetch_t86_days", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        night_screener.tpex,
        "fetch_inst_days",
        AsyncMock(return_value=_five_days(lambda: [{"stock_id": "3081", "foreign_net": 1.0, "trust_net": 1.0}])),
    )

    result = await night_screener.execute()

    assert result.data_date == ""  # 湊不滿 5 日 = 數據源異常


async def test_execute_anomaly_when_all_deep_checks_mismatch(monkeypatch):
    universe = {"2330": ("台積電", "半導體業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [{"stock_id": "2330", "foreign_net": 1000.0, "trust_net": 1000.0}],
        tpex_rows=lambda: [],
    )
    monkeypatch.setattr(
        night_screener.finmind,
        "fetch_month_revenue",
        AsyncMock(return_value=_rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 130.0)])),
    )
    monkeypatch.setattr(
        night_screener.finmind, "fetch_daily_price", AsyncMock(return_value=pd.DataFrame({"x": [1]}))
    )
    monkeypatch.setattr(
        night_screener, "_technical_verdict", lambda price, d: ("mismatch", {})
    )

    result = await night_screener.execute()

    assert result.data_date == ""  # 整批日期不一致 = 數據源異常，不得偽裝成零檔
```

注意：`tpex_rows=lambda: []` 會產生空 DataFrame——`_merge_days` 的 concat 仍成立（上櫃當日沒有任何法人動作極罕見但格式合法），這是刻意讓最後一個測試只有一檔進深度驗證。

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_night_screener.py -q -k execute`
Expected: FAIL，`AttributeError: ... has no attribute 'execute'`

- [ ] **Step 3: 在 `services/night_screener.py` 檔尾附加**

```python
# ── 漏斗執行 ────────────────────────────────────────────────────


async def execute() -> NightScanResult:
    """全市場掃描：連買初篩 → 前 DEEP_CAP 檔深度驗證 → 通過清單。"""
    universe = await twse.get_universe()
    twse_days, tpex_days = await asyncio.gather(
        twse.fetch_t86_days(need=STREAK_WINDOW),
        tpex.fetch_inst_days(need=STREAK_WINDOW),
    )
    if not universe or len(twse_days) < STREAK_WINDOW or len(tpex_days) < STREAK_WINDOW:
        return NightScanResult(data_date="")
    merged = _merge_days(twse_days, tpex_days)
    if merged is None:
        return NightScanResult(data_date="")
    data_date = merged[0][0]

    twse_ids = set(twse_days[0][1]["stock_id"].astype(str)) if not twse_days[0][1].empty else set()
    latest_ids = merged[0][1]["stock_id"].astype(str) if not merged[0][1].empty else pd.Series(dtype=str)
    ids = [s for s in dict.fromkeys(latest_ids) if s in universe]
    if not ids:
        return NightScanResult(data_date=data_date)
    index = pd.Index(ids)

    table = _streak_table(merged, index)
    hits = table[
        (table["trust_streak"] >= TRUST_STREAK)
        | (table["foreign_streak"] >= FOREIGN_STREAK)
    ].sort_values(["trust_streak", "trust_net_3d"], ascending=[False, False])
    streak_passed = len(hits)
    shortlist = hits.head(DEEP_CAP)

    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(ticker: str, row: pd.Series) -> tuple[str, NightCandidate | None]:
        async with sem:
            rev = await finmind.fetch_month_revenue(ticker, months=14)
        ok, yoy, mom = _revenue_ok(rev)
        if not ok:
            return "rev", None
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=120)
        verdict, tech = _technical_verdict(price, data_date)
        if verdict != "pass":
            return verdict, None
        name, industry = universe[ticker]
        market = "上市" if ticker in twse_ids else "上櫃"
        facts = [
            f"收盤 {tech['close']:.2f}｜量為 5 日均量 {tech['vol_ratio']:.2f} 倍（窒息量）",
            (
                f"投信連買 {int(row['trust_streak'])} 天、外資連買 {int(row['foreign_streak'])} 天"
                f"（近 3 日投信買超 {row['trust_net_3d'] / 1000:+,.0f} 張）"
            ),
            (
                f"MACD 綠柱收斂 {tech['osc_prev']:.2f} → {tech['osc']:.2f}｜"
                f"K {tech['k']:.1f} / D {tech['d']:.1f}"
            ),
            f"月營收 YoY {yoy:+.1f}%、MoM {mom:+.1f}%",
        ]
        return "pass", NightCandidate(ticker, name, industry, market, facts)

    results = await asyncio.gather(
        *(check(str(t), row) for t, row in shortlist.iterrows()),
        return_exceptions=True,
    )

    candidates: list[NightCandidate] = []
    revenue_passed = 0
    mismatch = 0
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("夜掃個股深度檢查失敗，已跳過該檔：%s", r)
            continue
        tag, cand = r
        if tag == "mismatch":
            mismatch += 1
            continue
        if tag in ("fail", "pass"):
            revenue_passed += 1
        if tag == "pass" and cand is not None:
            candidates.append(cand)

    deep_checked = len(shortlist)
    if deep_checked and mismatch == deep_checked:
        # FinMind 與法人日報基準日整批不一致 → 數據源異常，嚴禁包裝成零檔通過
        logger.warning("夜掃 %d 檔深度驗證全因日期不一致跳過，回報數據源異常", mismatch)
        return NightScanResult(data_date="")

    return NightScanResult(
        data_date=data_date,
        streak_passed=streak_passed,
        deep_checked=deep_checked,
        revenue_passed=revenue_passed,
        skipped_mismatch=mismatch,
        candidates=candidates,
    )
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_night_screener.py -q`
Expected: 全數 passed

- [ ] **Step 5: Commit**

```powershell
git add services/night_screener.py tests/services/test_night_screener.py
git commit -m "feat: night scan funnel execute() (module H)"
```

### Task 10: `cogs/night_scan.py`（指令、Embed、排程入口）

**Files:**
- Create: `cogs/night_scan.py`
- Test: `tests/cogs/test_night_scan_cog.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/cogs/test_night_scan_cog.py`）

```python
from cogs import night_scan
from services.night_screener import NightCandidate, NightScanResult


def _result(**kw):
    base = dict(
        data_date="2026-07-09",
        streak_passed=120,
        deep_checked=40,
        revenue_passed=12,
        skipped_mismatch=0,
        candidates=[],
    )
    base.update(kw)
    return NightScanResult(**base)


def test_commands_registered_with_chinese_names():
    assert night_scan.NightScanCog.night_subscribe.name == "夜掃訂閱"
    assert night_scan.NightScanCog.night_unsubscribe.name == "夜掃退訂"
    assert night_scan.NightScanCog.night_scan_now.name == "夜掃"


def test_anomaly_embed_distinguishes_data_failure():
    embed = night_scan.build_scan_embed(NightScanResult(data_date=""))
    assert "數據源暫時無法取得" in embed.description
    assert "沒有" not in embed.description  # 不得偽裝成「無標的通過」


def test_zero_pass_embed_shows_funnel_and_cap_note():
    embed = night_scan.build_scan_embed(_result())
    assert "今日無符合全部條件的標的" in embed.description
    assert "120" in embed.description and "40" in embed.description and "12" in embed.description
    assert "80 檔連買標的未進入深度驗證" in embed.description  # 120-40


def test_candidates_embed_lists_market_and_facts():
    cand = NightCandidate(
        "3081", "聯亞", "光電業", "上櫃",
        ["收盤 50.00｜量為 5 日均量 0.60 倍（窒息量）", "月營收 YoY +30.0%、MoM +5.0%"],
    )
    embed = night_scan.build_scan_embed(_result(candidates=[cand]))
    assert embed.fields[0].name == "3081 聯亞（上櫃·光電業）"
    assert "窒息量" in embed.fields[0].value
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_night_scan_cog.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'cogs.night_scan'`

- [ ] **Step 3: 建立 `cogs/night_scan.py`**

```python
"""模組 H：夜間策略掃描「法人鎖碼·窒息量築底」。

- /夜掃訂閱 /夜掃退訂  頻道級推播訂閱 (比照 /track_add 的頻道綁定模式)
- /夜掃               立即執行 (當日結果快取，重複查詢不重跑)
- run_night_scan()    APScheduler 於週一至週五 21:00 呼叫；
                      以「法人日報基準日 == 今天」判定今日有開盤，休市靜默跳過
"""
from __future__ import annotations

import logging
from datetime import date

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, select

from db.models import NightScanSub
from db.session import SessionFactory
from services import night_screener
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

TITLE = "🌙 夜間策略掃描｜法人鎖碼·窒息量築底"
RULE_TEXT = (
    "投信連 3 買或外資連 2 買 ＋ 月營收 YoY>20% 且 MoM>0 ＋ "
    "MACD 綠柱收斂 ＋ KD 低檔金叉 ＋ 窒息量縮"
)
FOOTER_TEXT = "上市＋上櫃 · 純量化篩選 · 僅供研究參考，非投資建議"


def _funnel_text(result: night_screener.NightScanResult) -> str:
    text = (
        f"法人連買初篩 **{result.streak_passed}** 檔 → "
        f"深度驗證 **{result.deep_checked}** 檔 → "
        f"營收關通過 **{result.revenue_passed}** 檔 → "
        f"全條件通過 **{len(result.candidates)}** 檔"
        f"（數據基準日 {result.data_date}）"
    )
    beyond = result.streak_passed - result.deep_checked
    if beyond > 0:
        text += f"\n⚙️ 另有 {beyond} 檔連買標的未進入深度驗證（FinMind 免費額度上限）"
    if result.skipped_mismatch:
        text += f"\n⚙️ {result.skipped_mismatch} 檔因數據日期不一致跳過"
    return text


def build_scan_embed(result: night_screener.NightScanResult) -> discord.Embed:
    if not result.data_date:
        # 數據源故障 ≠ 零檔通過：包裝成紀律性空手會誤導交易決策
        embed = discord.Embed(
            title=TITLE,
            description=(
                f"（{RULE_TEXT}）\n\n"
                "⚠️ 數據源暫時無法取得，本次掃描未能產出，請稍後再試。"
            ),
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    funnel = _funnel_text(result)
    if not result.candidates:
        embed = discord.Embed(
            title=TITLE,
            description=f"（{RULE_TEXT}）\n\n今日無符合全部條件的標的。\n\n{funnel}",
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    embed = discord.Embed(
        title=TITLE,
        description=f"（{RULE_TEXT}）\n\n{funnel}",
        color=discord.Color.purple(),
    )
    for c in result.candidates[:25]:  # Discord Embed field 上限 25
        embed.add_field(
            name=f"{c.ticker} {c.name}（{c.market}·{c.industry}）",
            value="\n".join(c.facts),
            inline=False,
        )
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class NightScanCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # 當日掃描結果快取 (15:30 發布線見 DailyCache；21:00 後跑的結果當日有效)
        self._cache: DailyCache[night_screener.NightScanResult] = DailyCache()

    async def _scan(self) -> night_screener.NightScanResult:
        cached = self._cache.get("night")
        if cached is not None:
            return cached
        result = await night_screener.execute()
        if result.data_date:  # 數據源異常不快取，可立即重試
            self._cache.set("night", result)
        return result

    @app_commands.command(
        name="夜掃訂閱", description="本頻道訂閱夜間策略掃描（開盤日 21:00 自動推播）"
    )
    async def night_subscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            existing = await session.get(NightScanSub, interaction.channel_id)
            if existing is None:
                session.add(
                    NightScanSub(
                        channel_id=interaction.channel_id,
                        guild_id=interaction.guild_id or 0,
                    )
                )
                await session.commit()
        await interaction.response.send_message(
            "✅ 本頻道已訂閱夜間策略掃描，每個開盤日 21:00 自動推播。"
        )

    @app_commands.command(name="夜掃退訂", description="本頻道取消夜間策略掃描推播")
    async def night_unsubscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            result = await session.execute(
                delete(NightScanSub).where(
                    NightScanSub.channel_id == interaction.channel_id
                )
            )
            await session.commit()
        if result.rowcount:
            await interaction.response.send_message("🗑️ 本頻道已退訂夜間策略掃描。", ephemeral=True)
        else:
            await interaction.response.send_message("❌ 本頻道原本就沒有訂閱。", ephemeral=True)

    @app_commands.command(
        name="夜掃", description="立即執行夜間策略掃描（法人鎖碼·窒息量築底）"
    )
    async def night_scan_now(self, interaction: discord.Interaction) -> None:
        # 全市場初篩 + 40 檔深度驗證可能耗時 1-3 分鐘，必須先 defer
        await interaction.response.defer(thinking=True)
        result = await self._scan()
        await interaction.followup.send(embed=build_scan_embed(result))

    async def run_night_scan(self) -> None:
        """排程入口 (週一至週五 21:00)。法人日報基準日 ≠ 今天 = 休市，靜默跳過。"""
        result = await self._scan()
        if result.data_date and result.data_date != date.today().isoformat():
            logger.info("夜掃：今日休市（最新法人日報 %s），跳過推播", result.data_date)
            return
        async with SessionFactory() as session:
            subs = (await session.execute(select(NightScanSub))).scalars().all()
        if not subs:
            logger.info("夜掃：無訂閱頻道，跳過推播")
            return
        embed = build_scan_embed(result)  # 數據源異常 (data_date 空) 也推播，讓訂閱者知道掃描失敗
        for sub in subs:
            try:
                channel = self.bot.get_channel(sub.channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(sub.channel_id)
                await channel.send(embed=embed)
            except Exception:
                logger.exception("夜掃推播至頻道 %s 失敗", sub.channel_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NightScanCog(bot))
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_night_scan_cog.py -q`
Expected: 4 passed

- [ ] **Step 5: Commit**

```powershell
git add cogs/night_scan.py tests/cogs/test_night_scan_cog.py
git commit -m "feat: night scan cog with channel subscription and 21:00 job (module H)"
```

### Task 11: bot.py 註冊 cog 與 21:00 排程

**Files:**
- Modify: `bot.py:25`（COGS）、`bot.py:70-112`（`_register_jobs`）、`bot.py:120`（on_ready 自我修復清單）

- [ ] **Step 1: 修改 `bot.py`**。(a) 第 25 行 COGS 清單加入 `"cogs.night_scan"`：

```python
COGS = ["cogs.alerts", "cogs.daily_report", "cogs.ai_analysis", "cogs.screener", "cogs.rank", "cogs.quote", "cogs.recommend", "cogs.night_scan"]
```

(b) `_register_jobs` 中 `report_cog` 區塊之後加入：

```python
        night_cog = self.get_cog("NightScanCog")
        if night_cog is not None:
            # 模組 H：開盤日 21:00 夜間策略掃描 (休市判定在 cog 內，以法人日報基準日為準)
            self.scheduler.add_job(
                night_cog.run_night_scan,
                trigger="cron",
                day_of_week="mon-fri",
                hour=21,
                minute=0,
                id="night_scan",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
        else:
            logger.error("NightScanCog 未載入，夜間掃描排程未註冊")
```

(c) `on_ready` 的 job 自我修復清單改為：

```python
        for job_id in ("market_scan", "reset_triggers", "daily_report", "night_scan"):
```

(d) 檔頭 docstring 的排程清單補一行 `週一至週五 21:00 → 模組 H 夜間策略掃描`。

- [ ] **Step 2: 驗證可 import 且全套測試綠**

```powershell
.venv\Scripts\python.exe -c "import bot; print('bot module OK')"
.venv\Scripts\python.exe -m pytest -q
```

Expected: `bot module OK`；全數 passed

- [ ] **Step 3: Commit**

```powershell
git add bot.py
git commit -m "feat: register night scan cog and 21:00 cron job"
```

### Task 12: `/help` 功能總覽

**Files:**
- Create: `cogs/help_info.py`（不叫 `help.py`，避免與內建混淆）
- Modify: `bot.py:25`（COGS 加 `"cogs.help_info"`）
- Test: `tests/cogs/test_help_cog.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/cogs/test_help_cog.py`）

```python
from cogs import help_info


def test_help_command_registered():
    assert help_info.HelpCog.help_cmd.name == "help"


def test_help_embed_covers_every_module_section():
    embed = help_info.build_help_embed()
    names = [f.name for f in embed.fields]
    for keyword in ("報價", "盤中監控", "盤後日報", "AI 股評", "選股", "籌碼排行", "夜間策略掃描"):
        assert any(keyword in n for n in names), f"缺 {keyword} 區塊"


def test_help_embed_explains_channel_binding_and_fits_limits():
    embed = help_info.build_help_embed()
    assert "在哪個頻道輸入指令" in embed.description
    for f in embed.fields:
        assert len(f.value) <= 1024  # Discord Embed field 上限
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_help_cog.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'cogs.help_info'`

- [ ] **Step 3: 建立 `cogs/help_info.py`**

```python
"""/help 全功能總覽。

靜態內容集中在 SECTIONS 一處：新增模組/指令時同步維護本表
(有測試檢查各模組區塊存在，漏更新會紅)。
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    ("📟 即時報價", [
        ("/quote 代號", "交易所級報價：成交價/漲跌/量/買賣一檔"),
    ]),
    ("🚨 盤中監控（頻道綁定）", [
        ("/alert_price", "觸價通知：漲破或跌破目標價"),
        ("/alert_indicator", "KD 黃金交叉、跌破均線通知"),
        ("/alert_list", "查看我的監控規則"),
        ("/alert_remove", "刪除監控規則（8 碼 ID）"),
    ]),
    ("📮 盤後日報（頻道綁定）", [
        ("/track_add 代號", "本頻道訂閱該股日報（開盤日 15:30 推播）"),
        ("/track_remove 代號", "取消訂閱"),
        ("/track_list", "查看本頻道追蹤清單"),
        ("/report_now 代號", "立即產生一份日報"),
    ]),
    ("🤖 AI 股評", [
        ("/why 代號", "首席分析師：解讀今日漲跌因果"),
        ("/revenue 代號", "會計師：月營收動能診斷"),
        ("/sentiment 代號", "行為金融專家：多空情緒佔比"),
    ]),
    ("🎯 智能選股", [
        ("/filter 策略", "三種固定策略全市場初篩 + Gemini 決選 3 檔"),
        ("/推薦 條件 檔數", "白話描述條件，AI 翻譯成量化因子後全市場篩選"),
    ]),
    ("📊 籌碼排行", [
        ("/rank_join", "外資+投信同步買超 Top 10"),
        ("/rank_ratio", "外資持股比日增幅 Top 10（中小型股）"),
        ("/rank_breakout", "帶量突破 Top 10"),
    ]),
    ("🌙 夜間策略掃描（頻道綁定）", [
        ("/夜掃訂閱", "本頻道訂閱（開盤日 21:00 自動推播）"),
        ("/夜掃退訂", "取消訂閱"),
        ("/夜掃", "立即掃描：法人鎖碼·窒息量築底（上市＋上櫃）"),
    ]),
]


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📖 StockMaster 功能總覽",
        description=(
            "標注「頻道綁定」的功能：**在哪個頻道輸入指令，通知/推播就發到那個頻道**，"
            "不需要輸入頻道 ID。"
        ),
        color=discord.Color.blurple(),
    )
    for title, cmds in SECTIONS:
        embed.add_field(
            name=title,
            value="\n".join(f"`{cmd}`｜{desc}" for cmd, desc in cmds),
            inline=False,
        )
    embed.set_footer(text="所有 AI 產出僅供研究參考，非投資建議")
    return embed


class HelpCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="help", description="機器人全功能總覽")
    async def help_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_help_embed(), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(HelpCog(bot))
```

- [ ] **Step 4: bot.py COGS 加入 `"cogs.help_info"`**（接在 `"cogs.night_scan"` 之後）

- [ ] **Step 5: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_help_cog.py -q`
Expected: 3 passed

- [ ] **Step 6: Commit**

```powershell
git add cogs/help_info.py bot.py tests/cogs/test_help_cog.py
git commit -m "feat: /help command overview grouped by module"
```

### Task 13: 文件更新、全套驗證、合併推送

**Files:**
- Modify: `docs/ARCHITECTURE.md`（模組表、數據源表、排程、快取、測試數）
- Modify: `README.md`（指令清單若有列，加 /夜掃系列與 /help）

- [ ] **Step 1: 更新 `docs/ARCHITECTURE.md`**
  - 第 2 節模組表加兩列：

```markdown
| H 夜間策略掃描 | `/夜掃*`；排程開盤日 21:00 | night_scan.py | night_screener, tpex, twse, finmind | 法人鎖碼·窒息量築底，上市+上櫃，頻道訂閱推播 |
| — 功能總覽 | `/help` | help_info.py | — | 靜態指令清單，標注頻道綁定 |
```

  - 第 3 節數據源表加一列：

```markdown
| **TPEx** (`services/tpex.py`) | 上櫃三大法人買賣超日報（模組 H） | www 接口帶西元日期可查歷史日；fields 名稱重複、解析用固定索引（row[10]=外資合計、row[13]=投信）；非交易日 stat=ok 但 data 空 |
```

  - 第 6 節快取表加一列（夜掃結果 / night_scan.py / DailyCache 同 15:30 線；異常不快取）。
  - 第 8 節排程加 21:00；表清單加 `night_scan_subs`。
  - 第 10 節測試數更新為實際數字（跑完 Step 3 後填）。
  - 標題下「最後更新」改 2026-07-12（涵蓋模組 A–H）。

- [ ] **Step 2: 更新 `README.md` 指令區**（若 README 列有指令清單，補 `/夜掃訂閱` `/夜掃退訂` `/夜掃` `/help`；沒有列就跳過）

- [ ] **Step 3: 全套測試 + 安全驗收**

```powershell
.venv\Scripts\python.exe -m pytest -q
Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"
```

Expected: 全數 passed；Select-String 無實碼命中（唯一允許例外是 scripts/）。

- [ ] **Step 4: 真實數據冒煙**（掃描引擎直接跑一次，看漏斗數字合理）

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv\Scripts\python.exe -c "import asyncio; from services import night_screener as ns; r = asyncio.run(ns.execute()); print('date:', r.data_date, '| streak:', r.streak_passed, '| deep:', r.deep_checked, '| rev:', r.revenue_passed, '| pass:', len(r.candidates), '| mismatch:', r.skipped_mismatch)"
```

Expected: `date:` 為最近交易日、`streak:` 數十到數百、無例外。（週末跑會用最近交易日數據，正常。）

- [ ] **Step 5: Commit 文件、合併回 main、推送**

```powershell
git add docs/ARCHITECTURE.md README.md
git commit -m "docs: architecture updates for module H, TPEx source, /help"
git checkout main
git merge feature/night-scan
.venv\Scripts\python.exe -m pytest -q
git push
```

Expected: merge 無衝突、測試綠、push 成功。
