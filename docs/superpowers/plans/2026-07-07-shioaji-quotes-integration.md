# Shioaji 行情整合 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用永豐金 Shioaji 交易所級即時報價升級盤中監控與新增 /quote 指令，yfinance 降級備援；不含任何下單路徑。

**Architecture:** 新增 `services/shioaji_client.py`（懶加載單例登入 + snapshot/kbars 包裝，全部 `asyncio.to_thread`）；`services/market.py` 改為 Shioaji 優先 → yfinance 備援的雙源 facade（函式簽名不變）；`cogs/alerts.py` 觸價路徑改批量抓價；新增 `cogs/quote.py`。

**Tech Stack:** shioaji>=1.2、discord.py v2、pandas、pytest（asyncio auto 模式，見 pytest.ini）

**Spec:** `docs/superpowers/specs/2026-07-07-shioaji-quotes-integration-design.md`

**重要安全約束：整個 codebase 不得出現 `place_order` 或任何下單 API 呼叫。`simulation=True` 為預設。**

**測試環境注意：** 一律用 `.venv/Scripts/python.exe -m pytest`（PATH 上裸的 `python` 是沒裝依賴的另一支）。Windows 主控台 cp950，跑腳本加 `$env:PYTHONIOENCODING='utf-8'`。

---

### Task 1: config 環境變數與依賴宣告

**Files:**
- Modify: `config.py`
- Modify: `.env.example`
- Modify: `requirements.txt`
- Test: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

建立 `tests/test_config.py`：

```python
import config


def test_env_bool_true_by_default():
    assert config.env_bool("NO_SUCH_ENV_VAR_XYZ", default=True) is True


def test_env_bool_parses_false_variants(monkeypatch):
    for raw in ("false", "False", "0", "no", " FALSE "):
        monkeypatch.setenv("MY_FLAG", raw)
        assert config.env_bool("MY_FLAG", default=True) is False


def test_env_bool_parses_true_variants(monkeypatch):
    for raw in ("true", "1", "yes"):
        monkeypatch.setenv("MY_FLAG", raw)
        assert config.env_bool("MY_FLAG", default=False) is True


def test_shioaji_settings_exist():
    assert isinstance(config.SHIOAJI_API_KEY, str)
    assert isinstance(config.SHIOAJI_SECRET_KEY, str)
    assert isinstance(config.SHIOAJI_SIMULATION, bool)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config.py -v`
Expected: FAIL with `AttributeError: module 'config' has no attribute 'env_bool'`

- [ ] **Step 3: Write minimal implementation**

`config.py` — 在 `FUGLE_API_KEY` 之後加入：

```python
def env_bool(name: str, default: bool) -> bool:
    """環境變數布林解析：false/0/no (不分大小寫) 為 False，true/1/yes 為 True。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    text = raw.strip().lower()
    if text in ("false", "0", "no"):
        return False
    if text in ("true", "1", "yes"):
        return True
    return default


# 永豐金 Shioaji (只作行情/查詢；simulation=True 為安全帶，行情數據仍為真實)
SHIOAJI_API_KEY: str = os.getenv("SHIOAJI_API_KEY", "")
SHIOAJI_SECRET_KEY: str = os.getenv("SHIOAJI_SECRET_KEY", "")
SHIOAJI_SIMULATION: bool = env_bool("SHIOAJI_SIMULATION", default=True)
```

`requirements.txt` — 在 `python-dotenv>=1.0.1` 之後加一行：

```
shioaji>=1.2
```

`.env.example` — 在既有 SHIOAJI 金鑰欄位下方補（若欄位不存在則一併加上）：

```
# Shioaji 模擬模式 (預設 true；bot 只作行情查詢，維持 true 即可)
SHIOAJI_SIMULATION=true
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/Scripts/python.exe -m pytest tests/test_config.py -v`
Expected: 4 passed

- [ ] **Step 5: Commit**

```bash
git add config.py requirements.txt .env.example tests/test_config.py
git commit -m "feat: add Shioaji config vars and runtime dependency"
```

---

### Task 2: services/shioaji_client.py — 連線管理與 Snapshot 資料結構

**Files:**
- Create: `services/shioaji_client.py`
- Test: `tests/services/test_shioaji_client.py`

- [ ] **Step 1: Write the failing tests**

建立 `tests/services/test_shioaji_client.py`：

```python
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pandas as pd
import pytest

import config
from services import shioaji_client


@pytest.fixture(autouse=True)
def _fresh_client_state(monkeypatch):
    # 模組級單例會跨測試殘留，每個測試都重置
    monkeypatch.setattr(shioaji_client, "_api", None)


async def test_snapshots_without_keys_returns_empty(monkeypatch):
    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "")
    assert await shioaji_client.snapshots(["2330"]) == {}


async def test_kbars_without_keys_returns_empty_df(monkeypatch):
    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "")
    df = await shioaji_client.kbars_5m("2330")
    assert df.empty


def test_normalize_strips_yahoo_suffix():
    assert shioaji_client._normalize("2330.TW") == "2330"
    assert shioaji_client._normalize("6488.TWO") == "6488"
    assert shioaji_client._normalize("2330") == "2330"


def test_snapshot_from_raw_maps_fields():
    raw = SimpleNamespace(
        code="2330",
        close=1000.0,
        change_rate=1.52,
        total_volume=25000,
        high=1010.0,
        low=985.0,
        buy_price=999.0,
        sell_price=1000.0,
        ts=1_751_868_000_000_000_000,  # ns epoch
    )
    snap = shioaji_client._snapshot_from(raw, "2330")
    assert snap.ticker == "2330"
    assert snap.close == 1000.0
    assert snap.change_pct == 1.52
    assert snap.volume == 25000
    assert snap.buy_price == 999.0
    assert snap.ts.tzinfo is not None  # 已轉為 Asia/Taipei aware datetime


def test_resample_5m_aggregates_ohlcv():
    # 10 根 1 分 K → 2 根 5 分 K。
    # shioaji 1 分 K 的 ts 是 bar「收盤」時間：首根收在 整點+1分，
    # 右閉右標籤下 09:01–09:05 歸入 09:05 bin、09:06–09:10 歸入 09:10 bin。
    minute_ns = 60 * 1_000_000_000
    base_ns = 1_751_868_000_000_000_000 + minute_ns  # 邊界 + 1 分鐘
    kb = pd.DataFrame(
        {
            "ts": [base_ns + i * minute_ns for i in range(10)],
            "Open": [10.0 + i for i in range(10)],
            "High": [11.0 + i for i in range(10)],
            "Low": [9.0 + i for i in range(10)],
            "Close": [10.5 + i for i in range(10)],
            "Volume": [100] * 10,
        }
    )
    out = shioaji_client._resample_5m(kb)
    assert len(out) == 2
    assert list(out.columns) == ["open", "high", "low", "close", "volume"]
    assert out.iloc[0]["open"] == 10.0     # 第一根的 first Open
    assert out.iloc[0]["high"] == 15.0     # 前 5 根的 max High
    assert out.iloc[0]["low"] == 9.0       # 前 5 根的 min Low
    assert out.iloc[0]["close"] == 14.5    # 第 5 根的 last Close
    assert out.iloc[0]["volume"] == 500


def test_resample_5m_empty_input():
    assert shioaji_client._resample_5m(pd.DataFrame()).empty


async def test_snapshots_resets_api_on_error(monkeypatch):
    # 呼叫失敗 → 單例被標記失效 (下次呼叫會重新登入)
    class BoomAPI:
        class Contracts:
            class Stocks:
                def __getitem__(self, key):
                    raise RuntimeError("connection lost")

            Stocks = Stocks()

    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "k")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "s")
    monkeypatch.setattr(shioaji_client, "_api", BoomAPI())
    result = await shioaji_client.snapshots(["2330"])
    assert result == {}
    assert shioaji_client._api is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/services/test_shioaji_client.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'services.shioaji_client'`

- [ ] **Step 3: Write the implementation**

建立 `services/shioaji_client.py`：

```python
"""永豐金 Shioaji 行情客戶端 (只作行情/查詢，絕不下單)。

設計約束 (spec 明定)：
  - 本模組與整個 codebase 嚴禁出現 place_order 或任何下單 API 路徑。
  - simulation=True 預設 (env SHIOAJI_SIMULATION 可覆蓋)；
    模擬模式行情為真實數據，此設定純為金鑰具交易權限的安全帶。
  - shioaji 為同步阻塞庫：所有 API 呼叫以 asyncio.to_thread 包裝。
  - 未設金鑰時所有函式回傳空值，本地開發不需金鑰 (market.py 會走 yfinance)。
  - 呼叫失敗 → 重置單例，下次呼叫自動重新登入；本輪交給呼叫端 fallback。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime

import pandas as pd

import config

logger = logging.getLogger(__name__)

# 模組級單例：Shioaji 同帳號併發 session 有上限，全 bot 共用一條連線
_api = None
_lock = asyncio.Lock()


@dataclass(frozen=True)
class Snapshot:
    """即時報價快照 (欄位語義對齊 shioaji StockSnapshot)。"""

    ticker: str
    close: float          # 最新成交價
    change_pct: float     # 漲跌幅 (%)
    volume: int           # 當日累計成交量 (張)
    high: float
    low: float
    buy_price: float | None   # 買一價
    sell_price: float | None  # 賣一價
    ts: datetime          # 交易所時間戳 (Asia/Taipei aware)


def _normalize(ticker: str) -> str:
    """去除 yahoo 風格後綴 (.TW/.TWO)，Shioaji 用純代號查 contract。"""
    return ticker.upper().removesuffix(".TWO").removesuffix(".TW")


def _snapshot_from(raw, ticker: str) -> Snapshot:
    """shioaji snapshot 原始物件 → Snapshot (ts 為 ns epoch)。"""
    ts_ns = int(getattr(raw, "ts", 0) or 0)
    return Snapshot(
        ticker=ticker,
        close=float(getattr(raw, "close", 0.0) or 0.0),
        change_pct=float(getattr(raw, "change_rate", 0.0) or 0.0),
        volume=int(getattr(raw, "total_volume", 0) or 0),
        high=float(getattr(raw, "high", 0.0) or 0.0),
        low=float(getattr(raw, "low", 0.0) or 0.0),
        buy_price=float(raw.buy_price) if getattr(raw, "buy_price", None) else None,
        sell_price=float(raw.sell_price) if getattr(raw, "sell_price", None) else None,
        ts=datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=config.TAIPEI_TZ),
    )


def _resample_5m(kb: pd.DataFrame) -> pd.DataFrame:
    """1 分 K (ts ns / Open / High / Low / Close / Volume) → 5 分 K。

    輸出欄位小寫 (open/high/low/close/volume)，與 yfinance 格式對齊，
    讓 cogs/alerts.py 的指標計算無感切換數據源。
    時間標籤取區間右端 (bar 收完的時間)。
    """
    if kb.empty:
        return pd.DataFrame()
    out = kb.copy()
    out["ts"] = pd.to_datetime(out["ts"], unit="ns")
    out = out.set_index("ts").sort_index()
    agg = (
        out.resample("5min", label="right", closed="right")
        .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
        .dropna(subset=["Close"])
    )
    agg.columns = [str(c).lower() for c in agg.columns]
    return agg


def _login():
    """同步登入 (在 to_thread 中執行)。lazy import：未裝 shioaji 不影響其他模組。"""
    import shioaji as sj

    api = sj.Shioaji(simulation=config.SHIOAJI_SIMULATION)
    api.login(
        api_key=config.SHIOAJI_API_KEY,
        secret_key=config.SHIOAJI_SECRET_KEY,
        contracts_timeout=10_000,  # 等商品檔載入完成，避免查 contract 撲空
    )
    return api


async def _get_api():
    """回傳已登入的 API 單例；未設金鑰或登入失敗回 None。"""
    global _api
    if not config.SHIOAJI_API_KEY or not config.SHIOAJI_SECRET_KEY:
        return None
    if _api is not None:
        return _api
    async with _lock:
        if _api is not None:  # 等鎖期間可能已被其他協程登入
            return _api
        try:
            _api = await asyncio.to_thread(_login)
            mode = "模擬" if config.SHIOAJI_SIMULATION else "正式"
            logger.info("Shioaji 登入成功 (%s模式)", mode)
        except Exception:
            logger.exception("Shioaji 登入失敗，本輪走備援數據源")
            return None
    return _api


def _reset() -> None:
    """呼叫失敗時標記單例失效，下次 _get_api 會重新登入。"""
    global _api
    _api = None


async def snapshots(tickers: list[str]) -> dict[str, Snapshot]:
    """批量即時報價 (一次 API 呼叫)。查無 contract 的代號不在回傳 dict 中。"""
    api = await _get_api()
    if api is None or not tickers:
        return {}

    def _fetch() -> dict[str, Snapshot]:
        norm_to_orig: dict[str, str] = {}
        contracts = []
        for t in tickers:
            norm = _normalize(t)
            contract = api.Contracts.Stocks[norm]
            if contract is None:
                logger.warning("Shioaji 查無 contract: %s", t)
                continue
            norm_to_orig[norm] = t
            contracts.append(contract)
        if not contracts:
            return {}
        result: dict[str, Snapshot] = {}
        for raw in api.snapshots(contracts):
            orig = norm_to_orig.get(str(raw.code))
            if orig:
                result[orig] = _snapshot_from(raw, orig)
        return result

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("Shioaji snapshots 失敗，重置連線")
        _reset()
        return {}


async def kbars_5m(ticker: str) -> pd.DataFrame:
    """當日 1 分 K → 5 分 K (欄位 open/high/low/close/volume)。失敗回空表。"""
    api = await _get_api()
    if api is None:
        return pd.DataFrame()

    def _fetch() -> pd.DataFrame:
        contract = api.Contracts.Stocks[_normalize(ticker)]
        if contract is None:
            return pd.DataFrame()
        today = datetime.now(config.TAIPEI_TZ).date().isoformat()
        kb = api.kbars(contract, start=today, end=today)
        return _resample_5m(pd.DataFrame({**kb}))

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("Shioaji kbars 失敗 (%s)，重置連線", ticker)
        _reset()
        return pd.DataFrame()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/services/test_shioaji_client.py -v`
Expected: 8 passed

注意 `test_snapshots_resets_api_on_error`：例外發生在 `_fetch` 內 (to_thread 中)，
會被 `except Exception` 捕獲並 `_reset()` — 若此測試失敗，檢查 `Contracts.Stocks`
的存取路徑是否真的進了 try 區塊。

- [ ] **Step 5: Commit**

```bash
git add services/shioaji_client.py tests/services/test_shioaji_client.py
git commit -m "feat: add Shioaji quotes client (login singleton, snapshots, 5m kbars)"
```

---

### Task 3: services/market.py 雙源 facade

**Files:**
- Modify: `services/market.py`
- Test: `tests/services/test_market.py`

- [ ] **Step 1: Write the failing tests**

建立 `tests/services/test_market.py`：

```python
from datetime import datetime
from unittest.mock import AsyncMock

import pandas as pd
import pytest

import config
from services import market, shioaji_client


def _snap(ticker: str, close: float) -> shioaji_client.Snapshot:
    return shioaji_client.Snapshot(
        ticker=ticker, close=close, change_pct=0.0, volume=0,
        high=0.0, low=0.0, buy_price=None, sell_price=None,
        ts=datetime.now(config.TAIPEI_TZ),
    )


async def test_latest_prices_prefers_shioaji(monkeypatch):
    monkeypatch.setattr(
        shioaji_client, "snapshots",
        AsyncMock(return_value={"2330": _snap("2330", 1000.0)}),
    )
    yf_mock = AsyncMock()
    monkeypatch.setattr(market, "_yf_latest_price", yf_mock)

    prices = await market.fetch_latest_prices(["2330"])

    assert prices == {"2330": 1000.0}
    yf_mock.assert_not_awaited()  # Shioaji 有數據就不打 yfinance


async def test_latest_prices_falls_back_per_missing_ticker(monkeypatch):
    monkeypatch.setattr(
        shioaji_client, "snapshots",
        AsyncMock(return_value={"2330": _snap("2330", 1000.0)}),
    )
    monkeypatch.setattr(market, "_yf_latest_price", AsyncMock(return_value=55.5))

    prices = await market.fetch_latest_prices(["2330", "2603"])

    assert prices == {"2330": 1000.0, "2603": 55.5}


async def test_latest_price_single_wraps_batch(monkeypatch):
    monkeypatch.setattr(
        market, "fetch_latest_prices", AsyncMock(return_value={"2330": 999.0})
    )
    assert await market.fetch_latest_price("2330") == 999.0


async def test_intraday_prefers_shioaji_kbars(monkeypatch):
    df = pd.DataFrame({"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [10]})
    monkeypatch.setattr(shioaji_client, "kbars_5m", AsyncMock(return_value=df))
    yf_mock = AsyncMock()
    monkeypatch.setattr(market, "_yf_intraday_5m", yf_mock)

    out = await market.fetch_intraday_5m("2330")

    assert not out.empty
    yf_mock.assert_not_awaited()


async def test_intraday_falls_back_to_yfinance(monkeypatch):
    monkeypatch.setattr(shioaji_client, "kbars_5m", AsyncMock(return_value=pd.DataFrame()))
    yf_df = pd.DataFrame({"close": [2.0]})
    monkeypatch.setattr(market, "_yf_intraday_5m", AsyncMock(return_value=yf_df))

    out = await market.fetch_intraday_5m("2330")

    assert list(out["close"]) == [2.0]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/services/test_market.py -v`
Expected: FAIL with `AttributeError: module 'services.market' has no attribute '_yf_latest_price'` (或 fetch_latest_prices 不存在)

- [ ] **Step 3: Rewrite services/market.py**

整檔改寫為：

```python
"""即時/盤中行情服務 — 雙源 facade。

Shioaji 交易所級即時報價優先；失敗或未設金鑰時無縫 fallback yfinance。
既有函式簽名不變，cogs 無感切換。
yfinance 為同步庫，一律以 asyncio.to_thread 包裝避免阻塞事件循環。
台股代號自動補 .TW 後綴 (上櫃 .TWO 由呼叫端指定完整代號亦可)。
"""
from __future__ import annotations

import asyncio
import logging

import pandas as pd
import yfinance as yf

from services import shioaji_client

logger = logging.getLogger(__name__)


def _yahoo_symbol(ticker: str) -> str:
    if ticker.upper().endswith((".TW", ".TWO")):
        return ticker.upper()
    return f"{ticker}.TW"


# ── yfinance 備援層 ─────────────────────────────────────────────


async def _yf_intraday_5m(ticker: str) -> pd.DataFrame:
    """今日 5 分鐘 K 線序列 (欄位標準化為小寫 open/high/low/close/volume)。"""

    def _fetch() -> pd.DataFrame:
        df = yf.Ticker(_yahoo_symbol(ticker)).history(period="1d", interval="5m")
        if df.empty:
            return df
        df.columns = [str(c).lower() for c in df.columns]
        return df

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("yfinance 盤中快照失敗: %s", ticker)
        return pd.DataFrame()


async def _yf_latest_price(ticker: str) -> float | None:
    df = await _yf_intraday_5m(ticker)
    if df.empty or "close" not in df.columns:
        return None
    return float(df["close"].iloc[-1])


# ── 對外介面 (Shioaji 優先 → yfinance 備援) ─────────────────────


async def fetch_latest_prices(tickers: list[str]) -> dict[str, float]:
    """批量最新成交價：一次 Shioaji snapshot 呼叫，缺漏者逐檔 fallback yfinance。"""
    prices: dict[str, float] = {}
    snaps = await shioaji_client.snapshots(tickers)
    for ticker, snap in snaps.items():
        if snap.close > 0:
            prices[ticker] = snap.close
    missing = [t for t in tickers if t not in prices]
    if missing:
        logger.info("Shioaji 缺 %d 檔報價，fallback yfinance: %s", len(missing), missing)
    for ticker in missing:
        price = await _yf_latest_price(ticker)
        if price is not None:
            prices[ticker] = price
    return prices


async def fetch_latest_price(ticker: str) -> float | None:
    """當前最新成交價 (單檔；批量場景請用 fetch_latest_prices)。"""
    return (await fetch_latest_prices([ticker])).get(ticker)


async def fetch_intraday_5m(ticker: str) -> pd.DataFrame:
    """今日 5 分 K：Shioaji 1 分 K 重採樣優先，失敗 fallback yfinance。"""
    df = await shioaji_client.kbars_5m(ticker)
    if not df.empty and "close" in df.columns:
        return df
    return await _yf_intraday_5m(ticker)


async def fetch_daily_history(ticker: str, period: str = "3mo") -> pd.DataFrame:
    """日 K 歷史 (供盤中 KD 判定)。Shioaji kbars 只有近期數據，維持 yfinance。"""

    def _fetch() -> pd.DataFrame:
        df = yf.Ticker(_yahoo_symbol(ticker)).history(period=period, interval="1d")
        if df.empty:
            return df
        df.columns = [str(c).lower() for c in df.columns]
        return df

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("yfinance 日 K 歷史失敗: %s", ticker)
        return pd.DataFrame()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/services/test_market.py -v`
Expected: 5 passed

- [ ] **Step 5: Run full suite (確認既有 34 個測試沒退步)**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: 全數 pass (34 舊 + 新增)

- [ ] **Step 6: Commit**

```bash
git add services/market.py tests/services/test_market.py
git commit -m "feat: dual-source market facade (Shioaji primary, yfinance fallback)"
```

---

### Task 4: cogs/alerts.py 觸價監控改批量抓價

**Files:**
- Modify: `cogs/alerts.py` (`run_market_scan`、`_scan_ticker`、`_evaluate`)
- Test: `tests/cogs/test_alerts_scan.py`

**改動意圖：** 觸價規則 (PRICE_GT/PRICE_LT) 只需最新價 → 整輪掃描先一次批量
`fetch_latest_prices()`；盤中 5 分 K 只在有指標規則 (BREAK_DOWN_MA/KD) 或
批量抓價缺漏時才逐檔抓。

- [ ] **Step 1: Write the failing tests**

建立 `tests/cogs/test_alerts_scan.py`：

```python
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from cogs.alerts import AlertsCog
from db.models import AlertRule
from services import market


def _price_rule(ticker: str = "2330", target: float = 900.0) -> AlertRule:
    return AlertRule(
        user_id=1, guild_id=1, channel_id=1,
        ticker=ticker, condition_type="PRICE_GT", target_value=target,
    )


def _ma_rule(ticker: str = "2330") -> AlertRule:
    return AlertRule(
        user_id=1, guild_id=1, channel_id=1,
        ticker=ticker, condition_type="BREAK_DOWN_MA", ma_period=20,
    )


@pytest.fixture()
def cog() -> AlertsCog:
    c = AlertsCog(bot=MagicMock())
    c._notify = AsyncMock()
    return c


async def test_price_only_rules_skip_intraday_fetch(cog, monkeypatch):
    # 純觸價規則 + snapshot 價已到手 → 不應再抓盤中 5 分 K
    intraday_mock = AsyncMock()
    monkeypatch.setattr(market, "fetch_intraday_5m", intraday_mock)

    await cog._scan_ticker("2330", [_price_rule(target=900.0)], snapshot_price=1000.0)

    intraday_mock.assert_not_awaited()
    cog._notify.assert_awaited_once()  # 1000 > 900 觸發


async def test_snapshot_missing_falls_back_to_intraday_close(cog, monkeypatch):
    df = pd.DataFrame({"close": [950.0], "high": [960.0], "low": [940.0]})
    monkeypatch.setattr(market, "fetch_intraday_5m", AsyncMock(return_value=df))

    await cog._scan_ticker("2330", [_price_rule(target=900.0)], snapshot_price=None)

    cog._notify.assert_awaited_once()


async def test_indicator_rule_with_empty_intraday_does_not_crash(cog, monkeypatch):
    # 指標規則但盤中數據抓不到 → 該規則本輪靜默跳過，不拋例外
    monkeypatch.setattr(market, "fetch_intraday_5m", AsyncMock(return_value=pd.DataFrame()))

    await cog._scan_ticker("2330", [_ma_rule()], snapshot_price=800.0)

    cog._notify.assert_not_awaited()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/cogs/test_alerts_scan.py -v`
Expected: FAIL with `TypeError: _scan_ticker() got an unexpected keyword argument 'snapshot_price'`

- [ ] **Step 3: Modify cogs/alerts.py**

`run_market_scan` 的分組迴圈段（`by_ticker` 建立之後）改為：

```python
        # 一次批量抓全部監控股的即時價 (Shioaji snapshot 一個 API 呼叫)
        prices = await market.fetch_latest_prices(list(by_ticker))

        for ticker, ticker_rules in by_ticker.items():
            try:
                await self._scan_ticker(ticker, ticker_rules, prices.get(ticker))
            except Exception:
                logger.exception("掃描 %s 時發生未捕獲異常", ticker)
```

`_scan_ticker` 整個方法改為：

```python
    async def _scan_ticker(
        self, ticker: str, rules: list[AlertRule], snapshot_price: float | None
    ) -> None:
        needs_intraday = any(
            r.condition_type in ("BREAK_DOWN_MA", "KD_GOLDEN_CROSS") for r in rules
        )
        intraday = pd.DataFrame()
        if needs_intraday or snapshot_price is None:
            intraday = await market.fetch_intraday_5m(ticker)

        latest_price = snapshot_price
        if latest_price is None:
            if intraday.empty or "close" not in intraday.columns:
                logger.warning("無法取得 %s 盤中數據，本輪跳過", ticker)
                return
            latest_price = float(intraday["close"].iloc[-1])

        needs_kd = any(r.condition_type == "KD_GOLDEN_CROSS" for r in rules)
        daily: pd.DataFrame | None = None
        if needs_kd:
            daily = await market.fetch_daily_history(ticker)

        for rule in rules:
            triggered, detail = self._evaluate(rule, latest_price, intraday, daily)
            if triggered:
                await self._notify(rule, ticker, latest_price, detail)
```

`_evaluate` 的兩個指標分支加上空表守衛（觸價分支不動）：

```python
        elif ctype == "BREAK_DOWN_MA" and rule.ma_period:
            if intraday.empty or "close" not in intraday.columns:
                return False, ""
            if indicators.is_break_down_ma(intraday["close"], latest_price, rule.ma_period):
                return True, f"最新價 {latest_price:.2f} 實時跌破 MA{rule.ma_period}"
        elif ctype == "KD_GOLDEN_CROSS" and daily is not None and not daily.empty:
            if intraday.empty or "high" not in intraday.columns:
                return False, ""
```

（KD 分支守衛加在 `df = daily.copy()` 之前，其餘邏輯不變。）

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/cogs/test_alerts_scan.py -v`
Expected: 3 passed

- [ ] **Step 5: Run full suite**

Run: `.venv/Scripts/python.exe -m pytest -q`
Expected: 全數 pass

- [ ] **Step 6: Commit**

```bash
git add cogs/alerts.py tests/cogs/test_alerts_scan.py
git commit -m "feat: batch snapshot prices in market scan, guard empty intraday"
```

---

### Task 5: cogs/quote.py — /quote 即時報價指令

**Files:**
- Create: `cogs/quote.py`
- Modify: `bot.py` (COGS 清單)
- Test: `tests/cogs/test_quote_cog.py`

- [ ] **Step 1: Write the failing tests**

建立 `tests/cogs/test_quote_cog.py`：

```python
from datetime import datetime

import discord

import config
from cogs.quote import _embed_from_snapshot
from services.shioaji_client import Snapshot


def _snap(change_pct: float) -> Snapshot:
    return Snapshot(
        ticker="2330", close=1000.0, change_pct=change_pct, volume=25000,
        high=1010.0, low=985.0, buy_price=999.0, sell_price=1000.0,
        ts=datetime(2026, 7, 7, 10, 30, tzinfo=config.TAIPEI_TZ),
    )


def test_embed_up_is_red():
    embed = _embed_from_snapshot("2330", "台積電", _snap(1.5))
    assert embed.color == discord.Color.red()      # 台股慣例：紅漲
    assert "1000" in embed.description or any("1000" in (f.value or "") for f in embed.fields)


def test_embed_down_is_green():
    embed = _embed_from_snapshot("2330", "台積電", _snap(-2.0))
    assert embed.color == discord.Color.green()    # 綠跌


def test_embed_contains_bid_ask():
    embed = _embed_from_snapshot("2330", "台積電", _snap(0.0))
    joined = " ".join(f"{f.name}{f.value}" for f in embed.fields)
    assert "999" in joined and "買" in joined
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/Scripts/python.exe -m pytest tests/cogs/test_quote_cog.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'cogs.quote'`

- [ ] **Step 3: Write cogs/quote.py**

```python
"""模組 F：/quote 即時報價 (Shioaji 交易所級數據，yfinance 備援)。"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import finmind, market, shioaji_client

logger = logging.getLogger(__name__)


def _price_color(change_pct: float) -> discord.Color:
    """台股慣例：紅漲綠跌，平盤灰。"""
    if change_pct > 0:
        return discord.Color.red()
    if change_pct < 0:
        return discord.Color.green()
    return discord.Color.light_grey()


def _embed_from_snapshot(ticker: str, name: str, snap: shioaji_client.Snapshot) -> discord.Embed:
    arrow = "▲" if snap.change_pct > 0 else ("▼" if snap.change_pct < 0 else "─")
    embed = discord.Embed(
        title=f"📈 即時報價｜{ticker} {name}",
        description=f"**{snap.close:.2f}**  {arrow} {snap.change_pct:+.2f}%",
        color=_price_color(snap.change_pct),
        timestamp=snap.ts,
    )
    embed.add_field(name="最高 / 最低", value=f"{snap.high:.2f} / {snap.low:.2f}", inline=True)
    embed.add_field(name="成交量", value=f"{snap.volume:,} 張", inline=True)
    if snap.buy_price is not None and snap.sell_price is not None:
        embed.add_field(
            name="買一 / 賣一", value=f"{snap.buy_price:.2f} / {snap.sell_price:.2f}", inline=True
        )
    embed.set_footer(text="數據來源：Shioaji 即時行情")
    return embed


def _embed_from_intraday(ticker: str, name: str, df) -> discord.Embed:
    close = float(df["close"].iloc[-1])
    high = float(df["high"].max()) if "high" in df.columns else close
    low = float(df["low"].min()) if "low" in df.columns else close
    embed = discord.Embed(
        title=f"📈 即時報價｜{ticker} {name}",
        description=f"**{close:.2f}**",
        color=discord.Color.light_grey(),
    )
    embed.add_field(name="今日最高 / 最低", value=f"{high:.2f} / {low:.2f}", inline=True)
    embed.set_footer(text="數據來源：yfinance (延遲報價，Shioaji 暫不可用)")
    return embed


class QuoteCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="quote", description="即時報價：成交價/漲跌/量/買賣一檔")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def quote(self, interaction: discord.Interaction, ticker: str) -> None:
        await interaction.response.defer(thinking=True)
        ticker = ticker.strip()
        name = await finmind.fetch_stock_name(ticker)

        snaps = await shioaji_client.snapshots([ticker])
        snap = snaps.get(ticker)
        if snap is not None and snap.close > 0:
            await interaction.followup.send(embed=_embed_from_snapshot(ticker, name, snap))
            return

        df = await market.fetch_intraday_5m(ticker)
        if df.empty or "close" not in df.columns:
            await interaction.followup.send(f"❌ 查無 **{ticker}** 的行情數據，請確認代號。")
            return
        await interaction.followup.send(embed=_embed_from_intraday(ticker, name, df))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(QuoteCog(bot))
```

`bot.py` COGS 清單改為：

```python
COGS = ["cogs.alerts", "cogs.daily_report", "cogs.ai_analysis", "cogs.screener", "cogs.rank", "cogs.quote"]
```

（以檔案實際現況為準：在既有清單尾端加 `"cogs.quote"`，不要動其他項目。）

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/Scripts/python.exe -m pytest tests/cogs/test_quote_cog.py -v`
Expected: 3 passed

- [ ] **Step 5: Commit**

```bash
git add cogs/quote.py bot.py tests/cogs/test_quote_cog.py
git commit -m "feat: add /quote real-time quote command"
```

---

### Task 6: 文件更新與整體驗證

**Files:**
- Modify: `README.md`

- [ ] **Step 1: 更新 README**

指令表加一列：

```markdown
| `/quote <代號>` | 即時報價：成交價/漲跌/量/買賣一檔 (Shioaji 即時行情) |
```

技術棧列表 `FinMind API ...` 該行之後加：

```markdown
- 永豐金 Shioaji API (即時報價/盤中 K 線；只作行情查詢，yfinance 備援)
```

專案結構區塊 `market.py` 該行改為，並在其下加一行：

```
  market.py             # 雙源行情 facade (Shioaji 優先 → yfinance 備援)
  shioaji_client.py     # Shioaji 行情客戶端 (登入單例/snapshot/kbars，不下單)
```

環境變數說明 (Zeabur 部署一節) 補充：`SHIOAJI_API_KEY`、`SHIOAJI_SECRET_KEY`
為選填 — 未設定時行情自動走 yfinance。

- [ ] **Step 2: 全套測試 + 匯入檢查**

```powershell
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -c "import bot; import cogs.quote; from services import market, shioaji_client; print('imports ok')"
```

Expected: 測試全過、imports ok

- [ ] **Step 3: 安全掃描 — 確認零下單路徑**

```powershell
# 期望：除了 scripts/shioaji_cert_test.py (認證測試腳本) 外零命中
Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"
```

Expected: 無任何輸出

- [ ] **Step 4: 本地冒煙 (條件性 — 需 .env 有金鑰且在平日 08:00–20:00 窗口內)**

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv/Scripts/python.exe -c "import asyncio; from services import shioaji_client; s = asyncio.run(shioaji_client.snapshots(['2330'])); print(s)"
```

Expected: 印出 `{'2330': Snapshot(ticker='2330', close=..., ...)}`；
若窗口外或無金鑰，印 `{}` 並在 log 看到走備援的訊息即符合設計。

- [ ] **Step 5: Commit**

```bash
git add README.md
git commit -m "docs: document Shioaji quotes integration"
```
