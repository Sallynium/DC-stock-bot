# 模組 I：晨間美股/夜盤簡報 實作計畫

日期：2026-07-16
對應設計文件：[docs/superpowers/specs/2026-07-16-morning-brief-design.md](../specs/2026-07-16-morning-brief-design.md)

**實測過的外部事實（不用重新探測）：**
- `api.Contracts.Futures.TXF["TXFR1"]`（item-style，跟既有 `Contracts.Stocks[norm]` 寫法一致）可查到台指期近月連續合約，`api.snapshots([contract])` 直接可用，**不需要期貨交易帳戶**（`futopt_account` 為 `None` 也不影響純讀報價）。
- NewsCatcher CatchAll：`POST https://catchall.newscatcherapi.com/catchAll/submit`（body `{"query": ..., "limit": >=10}`）→ `GET /catchAll/status/{job_id}` 輪詢 → `GET /catchAll/pull/{job_id}` 拉結果；header 用 `x-api-key`（不是 `x-api-token`，那是舊版 v3 search API 用的）。單一查詢實測 2 分鐘完成，回傳 `all_records[].enrichment.{news_headline, key_details, stock_price_change}`。
- Shioaji 的 `ts` 奈秒數已在 `_snapshot_from` 修好（已是台灣當地時間數字，不二次轉時區），`fetch_futures_snapshot` 直接複用該函式無需另外處理。

## Task 0: 建立 feature branch

```powershell
git checkout -b feature/morning-brief
```

---

## Task 1：`DailyCache` 增加可選 `boundary` 參數

**Files:**
- Modify: `services/dailycache.py`
- Test: `tests/services/test_dailycache.py`（追加）

- [ ] **Step 1: 寫失敗測試**（追加到 `tests/services/test_dailycache.py`）

```python
def test_custom_boundary_only_invalidates_across_midnight():
    # boundary=time(0,0) 時，time(0,0) 是全域最小值，
    # "created.time() < boundary" 恆為 False，等同只剩跨日檢查生效
    cache = DailyCache(now_fn=_clock([_t(6, 30), _t(23, 59)]), boundary=time(0, 0))
    cache.set("k", "v")
    assert cache.get("k") == "v"  # 同日內任何時間都不因跨越 15:30 而失效


def test_custom_boundary_still_expires_next_day():
    from datetime import time as _time

    cache = DailyCache(
        now_fn=_clock([_t(23, 0, day=6), _t(0, 1, day=7)]), boundary=_time(0, 0)
    )
    cache.set("k", "v")
    assert cache.get("k") is None
```

（記得在檔頭 `from datetime import datetime` 那行加上 `time`：`from datetime import datetime, time`）

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_dailycache.py -q`
Expected: FAIL，`TypeError: DailyCache.__init__() got an unexpected keyword argument 'boundary'`

- [ ] **Step 3: 修改 `services/dailycache.py`**

```python
class DailyCache(Generic[T]):
    def __init__(
        self,
        now_fn: Callable[[], datetime] | None = None,
        boundary: time = PUBLICATION_TIME,
    ) -> None:
        # now_fn 供測試注入假時鐘；正式路徑固定用台北時間
        # boundary 預設沿用證交所 15:30 發布線；傳入 time(0,0) 等同
        # 「只在跨日時失效」(適合非盤後發布類的一次性每日產出，如晨間簡報)
        self._store: dict[str, tuple[datetime, T]] = {}
        self._now = now_fn or (lambda: datetime.now(config.TAIPEI_TZ))
        self._boundary = boundary

    def get(self, key: str) -> T | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        created, value = entry
        now = self._now()
        if created.date() != now.date():
            return None
        if created.time() < self._boundary <= now.time():
            # 跨越發布線：盤前建立的快取已是舊交易日數據，強制重抓
            return None
        return value

    def set(self, key: str, value: T) -> None:
        self._store[key] = (self._now(), value)
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_dailycache.py -q`
Expected: 全數 passed（含既有 5 個測試不受影響）

- [ ] **Step 5: Commit**

```powershell
git add services/dailycache.py tests/services/test_dailycache.py
git commit -m "feat: DailyCache accepts custom invalidation boundary (module I)"
```

---

## Task 2：`services/us_market.py`（美股三大指數 + 台積電 ADR）

**Files:**
- Create: `services/us_market.py`
- Test: `tests/services/test_us_market.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/services/test_us_market.py`）

```python
from unittest.mock import MagicMock

import pandas as pd
import pytest

from services import us_market


def _fake_ticker(closes: list[float]):
    mock = MagicMock()
    mock.history.return_value = pd.DataFrame({"Close": closes})
    return mock


async def test_fetch_us_snapshot_returns_close_and_change_pct(monkeypatch):
    monkeypatch.setattr(
        us_market.yf, "Ticker", lambda symbol: _fake_ticker([100.0, 105.0])
    )
    result = await us_market.fetch_us_snapshot()
    assert result["dow"] == pytest.approx((105.0, 5.0))
    assert set(result.keys()) == {"dow", "sp500", "nasdaq", "tsm_adr"}


async def test_fetch_us_snapshot_skips_ticker_on_empty_history(monkeypatch):
    def fake_ticker_ctor(symbol):
        if symbol == "^DJI":
            return _fake_ticker([])
        return _fake_ticker([100.0, 105.0])

    monkeypatch.setattr(us_market.yf, "Ticker", fake_ticker_ctor)
    result = await us_market.fetch_us_snapshot()
    assert "dow" not in result
    assert "sp500" in result


async def test_fetch_us_snapshot_returns_empty_dict_on_total_failure(monkeypatch):
    def raise_ticker(symbol):
        raise RuntimeError("network down")

    monkeypatch.setattr(us_market.yf, "Ticker", raise_ticker)
    result = await us_market.fetch_us_snapshot()
    assert result == {}
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_us_market.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.us_market'`

- [ ] **Step 3: 建立 `services/us_market.py`**

```python
"""美股行情服務：晨間簡報 (模組 I) 用的美股三大指數 + 台積電 ADR 快照。

yfinance 為同步庫，一律以 asyncio.to_thread 包裝避免阻塞事件循環，
沿用 services/market.py 的既有慣例。單一標的失敗只跳過該檔，
不影響其餘標的 (呼叫端 services/morning_brief.py 再依整體 dict 是否為空
判斷整個「美股收盤」區塊是否要顯示降級文字)。
"""
from __future__ import annotations

import asyncio
import logging

import yfinance as yf

logger = logging.getLogger(__name__)

TICKERS = {
    "dow": "^DJI",
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "tsm_adr": "TSM",
}


def _fetch_one(symbol: str) -> tuple[float, float] | None:
    df = yf.Ticker(symbol).history(period="5d", interval="1d")
    if df.empty or len(df) < 2 or "Close" not in df.columns:
        return None
    closes = df["Close"]
    latest = float(closes.iloc[-1])
    prev = float(closes.iloc[-2])
    if prev <= 0:
        return None
    return latest, (latest / prev - 1) * 100


async def fetch_us_snapshot() -> dict[str, tuple[float, float]]:
    """回傳 {name: (close, change_pct)}；缺漏的標的不在字典中。"""
    result: dict[str, tuple[float, float]] = {}
    for name, symbol in TICKERS.items():
        try:
            pair = await asyncio.to_thread(_fetch_one, symbol)
        except Exception:
            logger.exception("yfinance 美股快照失敗: %s (%s)", name, symbol)
            continue
        if pair is not None:
            result[name] = pair
    return result
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_us_market.py -q`
Expected: 3 passed

- [ ] **Step 5: Commit**

```powershell
git add services/us_market.py tests/services/test_us_market.py
git commit -m "feat: US indices + TSMC ADR snapshot via yfinance (module I)"
```

---

## Task 3：`services/shioaji_client.py` 追加 `fetch_futures_snapshot`

**Files:**
- Modify: `services/shioaji_client.py`（檔尾附加）
- Test: `tests/services/test_shioaji_client.py`（追加）

- [ ] **Step 1: 寫失敗測試**（追加到 `tests/services/test_shioaji_client.py`）

```python
async def test_fetch_futures_snapshot_without_keys_returns_none(monkeypatch):
    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "")
    assert await shioaji_client.fetch_futures_snapshot() is None


async def test_fetch_futures_snapshot_maps_contract_and_snapshot(monkeypatch):
    raw = SimpleNamespace(
        code="TXFR1",
        close=44831.0,
        change_rate=-1.88,
        total_volume=12858,
        high=45450.0,
        low=44720.0,
        buy_price=44831.0,
        sell_price=44836.0,
        ts=1_784_201_460_000_000_000,
    )

    class FakeAPI:
        class Contracts:
            class Futures:
                TXF = {"TXFR1": SimpleNamespace(code="TXFR1")}

            Futures = Futures()

        @staticmethod
        def snapshots(contracts):
            return [raw]

    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "k")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "s")
    monkeypatch.setattr(shioaji_client, "_api", FakeAPI())

    snap = await shioaji_client.fetch_futures_snapshot()
    assert snap is not None
    assert snap.ticker == "TXFR1"
    assert snap.close == 44831.0
    assert snap.change_pct == -1.88


async def test_fetch_futures_snapshot_resets_api_on_error(monkeypatch):
    class BoomAPI:
        class Contracts:
            class Futures:
                def __getitem__(self, key):
                    raise RuntimeError("connection lost")

            Futures = Futures()

    monkeypatch.setattr(config, "SHIOAJI_API_KEY", "k")
    monkeypatch.setattr(config, "SHIOAJI_SECRET_KEY", "s")
    monkeypatch.setattr(shioaji_client, "_api", BoomAPI())
    result = await shioaji_client.fetch_futures_snapshot()
    assert result is None
    assert shioaji_client._api is None
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_shioaji_client.py -q -k futures`
Expected: FAIL，`AttributeError: ... has no attribute 'fetch_futures_snapshot'`

- [ ] **Step 3: 在 `services/shioaji_client.py` 檔尾附加**

```python
async def fetch_futures_snapshot(code: str = "TXFR1") -> Snapshot | None:
    """期貨即時報價 (預設台指期近月連續合約 TXFR1，模組 I 晨間簡報用)。

    僅供讀取報價，不需要期貨交易帳戶 (futopt_account)；
    實測 (2026-07-16) 純查報價在沒有期貨戶的帳號上依然可用。
    """
    api = await _get_api()
    if api is None:
        return None

    def _fetch() -> Snapshot | None:
        contract = api.Contracts.Futures.TXF[code]
        if contract is None:
            logger.warning("Shioaji 查無期貨 contract: %s", code)
            return None
        raws = api.snapshots([contract])
        if not raws:
            return None
        return _snapshot_from(raws[0], code)

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("Shioaji 期貨 snapshot 失敗 (%s)，重置連線", code)
        _reset()
        return None
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_shioaji_client.py -q`
Expected: 全數 passed

- [ ] **Step 5: Commit**

```powershell
git add services/shioaji_client.py tests/services/test_shioaji_client.py
git commit -m "feat: TXF night-session futures snapshot via Shioaji (module I)"
```

---

## Task 4：`services/newscatcher.py`（CatchAll 非同步任務客戶端）

**Files:**
- Create: `services/newscatcher.py`
- Modify: `config.py`、`.env.example`
- Test: `tests/services/test_newscatcher.py`（新建）

- [ ] **Step 1: `config.py` 加 `NEWSCATCHER_API_KEY`**

```python
NEWSCATCHER_API_KEY: str = os.getenv("NEWSCATCHER_API_KEY", "")
```

`.env.example` 對應加一行：

```
# NewsCatcher CatchAll API (選填；晨間簡報財經新聞來源，未設定該區塊自動降級)
NEWSCATCHER_API_KEY=your_newscatcher_api_key_if_applicable
```

- [ ] **Step 2: 寫失敗測試**（新建 `tests/services/test_newscatcher.py`）

```python
from unittest.mock import AsyncMock

import config
from services import newscatcher


async def test_fetch_morning_news_returns_empty_without_key(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "")
    assert await newscatcher.fetch_morning_news("台積電 ADR") == ""


async def test_poll_until_done_returns_data_on_completed(monkeypatch):
    monkeypatch.setattr(newscatcher.asyncio, "sleep", AsyncMock())
    responses = iter(
        [{"status": "fetching"}, {"status": "completed", "job_id": "abc"}]
    )
    monkeypatch.setattr(
        newscatcher, "_get_status", AsyncMock(side_effect=lambda job_id: next(responses))
    )
    result = await newscatcher.poll_until_done("abc", interval=0.01, timeout=1)
    assert result == {"status": "completed", "job_id": "abc"}


async def test_poll_until_done_returns_none_on_failed_status(monkeypatch):
    monkeypatch.setattr(
        newscatcher, "_get_status", AsyncMock(return_value={"status": "failed"})
    )
    result = await newscatcher.poll_until_done("abc", interval=0.01, timeout=1)
    assert result is None


async def test_poll_until_done_times_out(monkeypatch):
    monkeypatch.setattr(newscatcher.asyncio, "sleep", AsyncMock())
    get_status = AsyncMock(return_value={"status": "enriching"})
    monkeypatch.setattr(newscatcher, "_get_status", get_status)
    result = await newscatcher.poll_until_done("abc", interval=1, timeout=3)
    assert result is None
    assert get_status.await_count == 3  # max_attempts = timeout // interval


def test_build_news_summary_formats_records():
    records = [
        {
            "enrichment": {
                "news_headline": "台積電Q2淨利大增77%",
                "key_details": "AI需求強勁",
                "stock_price_change": "-3.5%",
            }
        }
    ]
    summary = newscatcher.build_news_summary(records)
    assert "台積電Q2淨利大增77%" in summary
    assert "AI需求強勁" in summary
    assert "-3.5%" in summary


def test_build_news_summary_empty_records_returns_empty_string():
    assert newscatcher.build_news_summary([]) == ""


async def test_fetch_morning_news_full_pipeline(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "k")
    monkeypatch.setattr(newscatcher, "submit_job", AsyncMock(return_value="job1"))
    monkeypatch.setattr(
        newscatcher, "poll_until_done", AsyncMock(return_value={"status": "completed"})
    )
    monkeypatch.setattr(
        newscatcher,
        "fetch_results",
        AsyncMock(return_value=[{"enrichment": {"news_headline": "測試新聞"}}]),
    )
    result = await newscatcher.fetch_morning_news("台積電 ADR")
    assert "測試新聞" in result


async def test_fetch_morning_news_returns_empty_when_submit_fails(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "k")
    monkeypatch.setattr(newscatcher, "submit_job", AsyncMock(return_value=None))
    result = await newscatcher.fetch_morning_news("台積電 ADR")
    assert result == ""
```

- [ ] **Step 3: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_newscatcher.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.newscatcher'`

- [ ] **Step 4: 建立 `services/newscatcher.py`**

```python
"""NewsCatcher CatchAll 非同步搜尋 API 客戶端 (模組 I 晨間簡報財經新聞來源)。

CatchAll 是任務制 API：送出查詢 (submit) → 輪詢狀態 (status) → 拉結果 (pull)。
單一查詢實測 (2026-07-16) 約 2 分鐘完成，官方文件寫最壞情況 10-15 分鐘。
帳號限制同時只能跑 1 個 job (Jobs_Concurrency=1)，故用模組級 asyncio.Lock()
序列化存取，避免 06:30 排程與使用者手動 /晨報 撞在一起搶任務名額。

未設 NEWSCATCHER_API_KEY 時直接回傳 ""，晨報該區塊顯示降級文字，
不影響其餘三個區塊 (沿用 shioaji_client.py 的「未設金鑰回空值」慣例)。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

import config

logger = logging.getLogger(__name__)

BASE_URL = "https://catchall.newscatcherapi.com"
POLL_INTERVAL_SECONDS = 45.0
POLL_TIMEOUT_SECONDS = 720.0  # 12 分鐘，留安全邊際給 Discord followup 15 分鐘上限

_lock = asyncio.Lock()


def _headers() -> dict[str, str]:
    return {
        "x-api-key": config.NEWSCATCHER_API_KEY,
        "User-Agent": "StockMasterBot/1.0 (Discord stock assistant)",
    }


async def submit_job(query: str, limit: int = 10) -> str | None:
    """送出 CatchAll 查詢任務，回傳 job_id (失敗回 None)。"""
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.post(
                f"{BASE_URL}/catchAll/submit",
                json={"query": query, "limit": limit},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("job_id")
    except Exception:
        logger.exception("NewsCatcher 送出任務失敗 (query=%r)", query)
        return None


async def _get_status(job_id: str) -> dict[str, Any] | None:
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.get(
                f"{BASE_URL}/catchAll/status/{job_id}",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                resp.raise_for_status()
                return await resp.json()
    except Exception:
        logger.exception("NewsCatcher 查詢任務狀態失敗 (job_id=%s)", job_id)
        return None


async def poll_until_done(
    job_id: str,
    *,
    interval: float = POLL_INTERVAL_SECONDS,
    timeout: float = POLL_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """輪詢任務狀態直到 completed/failed 或逾時 (回傳 None)。

    用固定次數迴圈 (timeout // interval) 而非 wall-clock 比對，避免時間
    相依造成測試不穩定。
    """
    max_attempts = max(1, int(timeout / interval))
    for _ in range(max_attempts):
        data = await _get_status(job_id)
        if data is None:
            return None
        status = data.get("status")
        if status == "completed":
            return data
        if status == "failed":
            logger.warning("NewsCatcher 任務失敗 (job_id=%s)", job_id)
            return None
        await asyncio.sleep(interval)
    logger.warning("NewsCatcher 任務逾時 (job_id=%s, timeout=%.0fs)", job_id, timeout)
    return None


async def fetch_results(job_id: str) -> list[dict[str, Any]]:
    """拉取已完成任務的結果紀錄。"""
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.get(
                f"{BASE_URL}/catchAll/pull/{job_id}",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("all_records") or []
    except Exception:
        logger.exception("NewsCatcher 拉取結果失敗 (job_id=%s)", job_id)
        return []


def build_news_summary(records: list[dict[str, Any]], limit: int = 5) -> str:
    """結構化紀錄 → 文字摘要區塊 (供 Gemini context 組裝，比照 context_builder.py 慣例)。"""
    lines: list[str] = []
    for record in records[:limit]:
        enrichment = record.get("enrichment") or {}
        headline = enrichment.get("news_headline") or record.get("record_title") or ""
        if not headline:
            continue
        detail = enrichment.get("key_details") or ""
        change = enrichment.get("stock_price_change")
        line = f"- {headline}"
        if detail:
            line += f"：{detail}"
        if change:
            line += f"（股價變動：{change}）"
        lines.append(line)
    return "\n".join(lines)


async def fetch_morning_news(query: str) -> str:
    """完整流程：送出 → 輪詢 → 拉結果 → 摘要文字化。任一步驟失敗回傳 ""。"""
    if not config.NEWSCATCHER_API_KEY:
        return ""
    async with _lock:
        job_id = await submit_job(query)
        if job_id is None:
            return ""
        status_data = await poll_until_done(job_id)
        if status_data is None:
            return ""
        records = await fetch_results(job_id)
        return build_news_summary(records)
```

- [ ] **Step 5: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_newscatcher.py -q`
Expected: 8 passed

- [ ] **Step 6: Commit**

```powershell
git add services/newscatcher.py config.py .env.example tests/services/test_newscatcher.py
git commit -m "feat: NewsCatcher CatchAll async job client (module I)"
```

---

## Task 5：`services/gemini_ai.py` 追加 `morning_brief()`

**Files:**
- Modify: `services/gemini_ai.py`（檔尾附加）
- Test: `tests/services/test_gemini_ai.py`（追加）

- [ ] **Step 1: 寫失敗測試**（追加到 `tests/services/test_gemini_ai.py`）

```python
async def test_morning_brief_returns_gemini_text():
    fake_response = MagicMock()
    fake_response.text = "美股收紅，台指期夜盤走弱，今日開盤可能震盪。"
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(return_value=fake_response)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("美股/台指期/新聞內容...")

    assert result == "美股收紅，台指期夜盤走弱，今日開盤可能震盪。"


async def test_morning_brief_returns_warning_on_exception():
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=RuntimeError("boom"))

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("美股/台指期/新聞內容...")

    assert result.startswith("⚠️")
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_gemini_ai.py -q -k morning_brief`
Expected: FAIL，`AttributeError: ... has no attribute 'morning_brief'`

- [ ] **Step 3: 在 `services/gemini_ai.py` 檔尾附加**

```python
MORNING_BRIEF_SYSTEM_PROMPT = (
    "你是一位總體經濟與台股開盤策略分析師。使用者會提供美股三大指數收盤、"
    "台積電 ADR 表現、台股夜盤（加權指期）收盤數據，以及相關財經新聞摘要。"
    "請用 2-3 句話，摘要這些數據對「今日台股開盤」可能的影響方向與程度，"
    "語氣中性、避免武斷預測漲跌，只做數據面的合理推論。"
    "若某項數據標記為「暫無法取得」，不得虛構該項數值，僅依現有數據推論。"
    "全文控制在 200 字以內。"
)


async def morning_brief(context: str) -> str:
    """晨間簡報摘要：綜合美股/夜盤/新聞數據，摘要對今日台股開盤的影響 (模組 I)。

    輸入為已組裝的結構化文字區塊 (美股指數/ADR/期貨/新聞)，屬歸納式摘要，
    flash 級模型即可勝任 (對照 analyze_theme 的理由)。
    """
    return await _generate(
        config.GEMINI_MODEL,
        MORNING_BRIEF_SYSTEM_PROMPT,
        context,
        log_label="Gemini 晨間簡報摘要",
        fail_message="⚠️ AI 晨間摘要引擎暫時無法回應，請稍後再試。",
    )
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_gemini_ai.py -q`
Expected: 全數 passed

- [ ] **Step 5: Commit**

```powershell
git add services/gemini_ai.py tests/services/test_gemini_ai.py
git commit -m "feat: Gemini morning-brief summary function (module I)"
```

---

## Task 6：`services/morning_brief.py`（純函式協調層）

**Files:**
- Create: `services/morning_brief.py`
- Test: `tests/services/test_morning_brief.py`（新建）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/services/test_morning_brief.py`）

```python
from datetime import datetime
from unittest.mock import AsyncMock

import config
from services import morning_brief
from services.shioaji_client import Snapshot


def _snapshot(close=44831.0, change_pct=-1.88):
    return Snapshot(
        ticker="TXFR1", close=close, change_pct=change_pct, volume=12858,
        high=45450.0, low=44720.0, buy_price=44831.0, sell_price=44836.0,
        ts=datetime.now(config.TAIPEI_TZ),
    )


async def test_execute_assembles_all_sections_on_full_success(monkeypatch):
    monkeypatch.setattr(
        morning_brief.us_market, "fetch_us_snapshot",
        AsyncMock(return_value={"dow": (44000.0, 1.2), "tsm_adr": (200.0, -3.5)}),
    )
    monkeypatch.setattr(
        morning_brief.shioaji_client, "fetch_futures_snapshot",
        AsyncMock(return_value=_snapshot()),
    )
    monkeypatch.setattr(
        morning_brief.newscatcher, "fetch_morning_news",
        AsyncMock(return_value="- 台積電Q2淨利大增77%"),
    )
    monkeypatch.setattr(
        morning_brief.gemini_ai, "morning_brief",
        AsyncMock(return_value="美股收紅，台指期夜盤走弱，今日開盤可能震盪。"),
    )

    result = await morning_brief.execute()

    assert result.us_indices["dow"] == (44000.0, 1.2)
    assert result.txf.close == 44831.0
    assert "台積電Q2淨利大增77%" in result.news_text
    assert result.blurb.startswith("美股收紅")


async def test_execute_degrades_each_section_independently(monkeypatch):
    monkeypatch.setattr(
        morning_brief.us_market, "fetch_us_snapshot", AsyncMock(return_value={})
    )
    monkeypatch.setattr(
        morning_brief.shioaji_client, "fetch_futures_snapshot", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        morning_brief.newscatcher, "fetch_morning_news", AsyncMock(return_value="")
    )
    monkeypatch.setattr(
        morning_brief.gemini_ai,
        "morning_brief",
        AsyncMock(return_value="⚠️ AI 晨間摘要引擎暫時無法回應，請稍後再試。"),
    )

    result = await morning_brief.execute()

    assert result.us_indices == {}
    assert result.txf is None
    assert result.news_text == ""
    assert result.blurb.startswith("⚠️")


def test_build_context_marks_missing_sections():
    result = morning_brief.MorningBriefResult()
    context = morning_brief._build_context(result)
    assert context.count("暫無法取得") == 3


def test_build_context_includes_available_data():
    result = morning_brief.MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2)},
        txf=_snapshot(),
        news_text="- 測試新聞",
    )
    context = morning_brief._build_context(result)
    assert "道瓊工業指數" in context
    assert "44,000.00" in context
    assert "測試新聞" in context
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_morning_brief.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'services.morning_brief'`

- [ ] **Step 3: 建立 `services/morning_brief.py`**

```python
"""模組 I：晨間美股/夜盤簡報執行引擎。

spec: docs/superpowers/specs/2026-07-16-morning-brief-design.md
彙整美股三大指數、台積電 ADR (yfinance)、台股夜盤台指期 (Shioaji)、
財經新聞摘要 (NewsCatcher)，交給 Gemini 摘要對今日台股開盤的影響。

四個區塊各自獨立降級：任一數據源失敗只在該區塊標記為不可用，
不拖垮整份簡報 (沿用「數據源故障 ≠ 沒有標的通過」的誠實原則)。
三個數據源彼此獨立，用 asyncio.gather 併行擷取——新聞任務耗時最久
(可達 12 分鐘)，不應讓美股/期貨等秒級查詢陪著它依序等待。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from services import gemini_ai, newscatcher, shioaji_client, us_market

logger = logging.getLogger(__name__)

NEWS_QUERY = "台積電 ADR 或 美股大盤 或 半導體類股 今日重大財經新聞"

US_LABELS = {
    "dow": "道瓊工業指數",
    "sp500": "S&P 500",
    "nasdaq": "那斯達克",
    "tsm_adr": "台積電 ADR",
}


@dataclass
class MorningBriefResult:
    us_indices: dict[str, tuple[float, float]] = field(default_factory=dict)
    txf: shioaji_client.Snapshot | None = None
    news_text: str = ""
    blurb: str = ""


def _build_context(result: MorningBriefResult) -> str:
    lines: list[str] = []

    if result.us_indices:
        lines.append("【美股收盤】")
        for key, label in US_LABELS.items():
            if key in result.us_indices:
                close, change_pct = result.us_indices[key]
                lines.append(f"- {label}：{close:,.2f}（{change_pct:+.2f}%）")
    else:
        lines.append("【美股收盤】暫無法取得")

    if result.txf is not None:
        lines.append(
            f"【台指期夜盤】收盤 {result.txf.close:,.0f}（{result.txf.change_pct:+.2f}%）"
        )
    else:
        lines.append("【台指期夜盤】暫無法取得")

    if result.news_text:
        lines.append("【相關財經新聞】")
        lines.append(result.news_text)
    else:
        lines.append("【相關財經新聞】暫無法取得")

    return "\n".join(lines)


async def execute() -> MorningBriefResult:
    """彙整四個區塊；任一區塊失敗只影響該區塊，不中斷其餘流程。"""
    result = MorningBriefResult()
    us_indices, txf, news_text = await asyncio.gather(
        us_market.fetch_us_snapshot(),
        shioaji_client.fetch_futures_snapshot(),
        newscatcher.fetch_morning_news(NEWS_QUERY),
    )
    result.us_indices = us_indices
    result.txf = txf
    result.news_text = news_text
    context = _build_context(result)
    result.blurb = await gemini_ai.morning_brief(context)
    return result
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/services/test_morning_brief.py -q`
Expected: 全數 passed

- [ ] **Step 5: Commit**

```powershell
git add services/morning_brief.py tests/services/test_morning_brief.py
git commit -m "feat: morning brief orchestration service (module I)"
```

---

## Task 7：`db/models.py` 追加 `MorningBriefSub`

**Files:**
- Modify: `db/models.py`（檔尾附加）
- Test: `tests/db/test_models.py`（追加）

- [ ] **Step 1: 寫失敗測試**（追加到 `tests/db/test_models.py`；檔頭 import 改為
      `from db.models import Base, MorningBriefSub, NightScanSub`）

```python
async def test_morning_brief_sub_roundtrip(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test2.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add(MorningBriefSub(channel_id=789, guild_id=456))
        await session.commit()

    async with factory() as session:
        row = await session.get(MorningBriefSub, 789)

    assert row is not None
    assert row.guild_id == 456
    assert row.created_at is not None
    await engine.dispose()
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/db/test_models.py -q`
Expected: FAIL，`ImportError: cannot import name 'MorningBriefSub'`

- [ ] **Step 3: 在 `db/models.py` 檔尾附加**

```python
class MorningBriefSub(Base):
    """晨間美股/夜盤簡報 (模組 I) 的推播頻道訂閱：channel 級、冪等。"""

    __tablename__ = "morning_brief_subs"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
```

- [ ] **Step 4: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/db/test_models.py -q`
Expected: 2 passed

- [ ] **Step 5: Commit**

```powershell
git add db/models.py tests/db/test_models.py
git commit -m "feat: morning_brief_subs subscription table (module I)"
```

---

## Task 8：`cogs/morning_brief.py`（指令、Embed、排程入口）+ `/help` 更新

**Files:**
- Create: `cogs/morning_brief.py`
- Modify: `cogs/help_info.py`（SECTIONS 加一組）
- Test: `tests/cogs/test_morning_brief_cog.py`（新建）、`tests/cogs/test_help_cog.py`（關鍵字加一個）

- [ ] **Step 1: 寫失敗測試**（新建 `tests/cogs/test_morning_brief_cog.py`）

```python
from datetime import datetime

import config
from cogs import morning_brief as morning_brief_cog
from services.morning_brief import MorningBriefResult
from services.shioaji_client import Snapshot


def _snapshot():
    return Snapshot(
        ticker="TXFR1", close=44831.0, change_pct=-1.88, volume=12858,
        high=45450.0, low=44720.0, buy_price=44831.0, sell_price=44836.0,
        ts=datetime.now(config.TAIPEI_TZ),
    )


def test_commands_registered_with_chinese_names():
    assert morning_brief_cog.MorningBriefCog.morning_subscribe.name == "晨報訂閱"
    assert morning_brief_cog.MorningBriefCog.morning_unsubscribe.name == "晨報退訂"
    assert morning_brief_cog.MorningBriefCog.morning_brief_now.name == "晨報"


def test_embed_shows_all_sections_on_full_success():
    result = MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2), "tsm_adr": (200.0, -3.5)},
        txf=_snapshot(),
        news_text="- 台積電Q2淨利大增77%",
        blurb="美股收紅，台指期夜盤走弱，今日開盤可能震盪。",
    )
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert "道瓊工業指數" in values["📈 美股收盤"]
    assert "44,831" in values["🌙 台指期夜盤"]
    assert "台積電Q2淨利大增77%" in values["📰 相關財經新聞"]
    assert "美股收紅" in values["🤖 今日開盤展望"]


def test_embed_marks_each_failed_section_independently():
    result = MorningBriefResult()  # 全部預設值 = 全部降級
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert values["📈 美股收盤"].startswith("⚠️")
    assert values["🌙 台指期夜盤"].startswith("⚠️")
    assert values["📰 相關財經新聞"].startswith("⚠️")
    assert values["🤖 今日開盤展望"].startswith("⚠️")


def test_embed_partial_failure_only_marks_failed_sections():
    result = MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2)},
        txf=None,
        news_text="- 測試新聞",
        blurb="測試摘要",
    )
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert not values["📈 美股收盤"].startswith("⚠️")
    assert values["🌙 台指期夜盤"].startswith("⚠️")
    assert not values["📰 相關財經新聞"].startswith("⚠️")
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_morning_brief_cog.py -q`
Expected: FAIL，`ModuleNotFoundError: No module named 'cogs.morning_brief'`

- [ ] **Step 3: 建立 `cogs/morning_brief.py`**

```python
"""模組 I：晨間美股/夜盤簡報「今日台股開盤前情報」。

- /晨報訂閱 /晨報退訂  頻道級推播訂閱 (比照 /夜掃訂閱 的頻道綁定模式)
- /晨報               立即執行 (當日結果快取，重複查詢不重跑；
                      不論部分區塊是否降級皆快取，避免同日重複觸發
                      NewsCatcher 帳號僅有的 1 個 job 名額)
- run_morning_brief() APScheduler 於週一至週五 06:30 呼叫
"""
from __future__ import annotations

import logging
from datetime import time

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, select

from db.models import MorningBriefSub
from db.session import SessionFactory
from services import morning_brief
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

TITLE = "🌅 晨間簡報｜美股收盤 · 台股夜盤 · 開盤前情報"
FOOTER_TEXT = "yfinance · Shioaji · NewsCatcher · 僅供研究參考，非投資建議"
_UNAVAILABLE = "⚠️ 該項數據暫時無法取得"


def build_brief_embed(result: morning_brief.MorningBriefResult) -> discord.Embed:
    embed = discord.Embed(title=TITLE, color=discord.Color.blurple())

    if result.us_indices:
        lines = [
            f"{label}：{result.us_indices[key][0]:,.2f}（{result.us_indices[key][1]:+.2f}%）"
            for key, label in morning_brief.US_LABELS.items()
            if key in result.us_indices
        ]
        embed.add_field(name="📈 美股收盤", value="\n".join(lines), inline=False)
    else:
        embed.add_field(name="📈 美股收盤", value=_UNAVAILABLE, inline=False)

    if result.txf is not None:
        embed.add_field(
            name="🌙 台指期夜盤",
            value=f"收盤 {result.txf.close:,.0f}（{result.txf.change_pct:+.2f}%）",
            inline=False,
        )
    else:
        embed.add_field(name="🌙 台指期夜盤", value=_UNAVAILABLE, inline=False)

    embed.add_field(
        name="📰 相關財經新聞",
        value=result.news_text if result.news_text else _UNAVAILABLE,
        inline=False,
    )
    embed.add_field(
        name="🤖 今日開盤展望",
        value=result.blurb if result.blurb else _UNAVAILABLE,
        inline=False,
    )
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class MorningBriefCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # boundary=time(0,0)：只在跨日時失效 (06:30 產出的簡報應維持到隔天，
        # 而非被 15:30 發布線誤判失效)。不論部分區塊是否降級皆快取——
        # NewsCatcher 帳號同時只能跑 1 個 job，快取太嚴格會導致同一天內
        # 反覆搶任務名額。
        self._cache: DailyCache[morning_brief.MorningBriefResult] = DailyCache(
            boundary=time(0, 0)
        )

    async def _brief(self) -> morning_brief.MorningBriefResult:
        cached = self._cache.get("morning")
        if cached is not None:
            return cached
        result = await morning_brief.execute()
        self._cache.set("morning", result)
        return result

    @app_commands.command(
        name="晨報訂閱", description="本頻道訂閱晨間美股/夜盤簡報（開盤日 06:30 自動推播）"
    )
    async def morning_subscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            existing = await session.get(MorningBriefSub, interaction.channel_id)
            if existing is None:
                session.add(
                    MorningBriefSub(
                        channel_id=interaction.channel_id,
                        guild_id=interaction.guild_id or 0,
                    )
                )
                await session.commit()
        await interaction.response.send_message(
            "✅ 本頻道已訂閱晨間簡報，每個開盤日 06:30 自動推播。"
        )

    @app_commands.command(name="晨報退訂", description="本頻道取消晨間簡報推播")
    async def morning_unsubscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            result = await session.execute(
                delete(MorningBriefSub).where(
                    MorningBriefSub.channel_id == interaction.channel_id
                )
            )
            await session.commit()
        if result.rowcount:
            await interaction.response.send_message("🗑️ 本頻道已退訂晨間簡報。", ephemeral=True)
        else:
            await interaction.response.send_message("❌ 本頻道原本就沒有訂閱。", ephemeral=True)

    @app_commands.command(name="晨報", description="立即產生晨間美股/夜盤簡報")
    async def morning_brief_now(self, interaction: discord.Interaction) -> None:
        # 首次未快取時，NewsCatcher 查詢可能耗時數分鐘，必須先 defer
        await interaction.response.defer(thinking=True)
        result = await self._brief()
        await interaction.followup.send(embed=build_brief_embed(result))

    async def run_morning_brief(self) -> None:
        """排程入口 (週一至週五 06:30)。"""
        result = await self._brief()
        async with SessionFactory() as session:
            subs = (await session.execute(select(MorningBriefSub))).scalars().all()
        if not subs:
            logger.info("晨報：無訂閱頻道，跳過推播")
            return
        embed = build_brief_embed(result)
        for sub in subs:
            try:
                channel = self.bot.get_channel(sub.channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(sub.channel_id)
                await channel.send(embed=embed)
            except Exception:
                logger.exception("晨報推播至頻道 %s 失敗", sub.channel_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MorningBriefCog(bot))
```

- [ ] **Step 4: `cogs/help_info.py` 的 `SECTIONS` 加一組**（接在模組 H 那組之後）

```python
    ("🌅 晨間美股/夜盤簡報（頻道綁定）", [
        ("/晨報訂閱", "本頻道訂閱（開盤日 06:30 自動推播）"),
        ("/晨報退訂", "取消訂閱"),
        ("/晨報", "立即產生：美股收盤＋台指期夜盤＋台積電ADR＋財經新聞"),
    ]),
```

`tests/cogs/test_help_cog.py` 的關鍵字清單加一個：`"晨間簡報"` 或
`"夜盤簡報"`（跟 `SECTIONS` 標題文字對應即可）。

- [ ] **Step 5: 跑測試確認通過**

Run: `.venv\Scripts\python.exe -m pytest tests/cogs/test_morning_brief_cog.py tests/cogs/test_help_cog.py -q`
Expected: 全數 passed

- [ ] **Step 6: Commit**

```powershell
git add cogs/morning_brief.py cogs/help_info.py tests/cogs/test_morning_brief_cog.py tests/cogs/test_help_cog.py
git commit -m "feat: morning brief cog with channel subscription and 06:30 job (module I)"
```

---

## Task 9：`bot.py` 註冊 cog 與 06:30 排程

**Files:**
- Modify: `bot.py`

- [ ] **Step 1: 修改 `bot.py`**

(a) 檔頭 docstring 排程清單補一行：

```
  週一至週五 06:30                  → 模組 I 晨間美股/夜盤簡報
```

(b) `COGS` 清單在 `"cogs.night_scan"` 之後、`"cogs.help_info"` 之前插入
`"cogs.morning_brief"`：

```python
COGS = ["cogs.alerts", "cogs.daily_report", "cogs.ai_analysis", "cogs.screener", "cogs.rank", "cogs.quote", "cogs.recommend", "cogs.night_scan", "cogs.morning_brief", "cogs.help_info"]
```

(c) `_register_jobs` 中 `night_cog` 區塊之後加入：

```python
        morning_cog = self.get_cog("MorningBriefCog")
        if morning_cog is not None:
            # 模組 I：開盤日 06:30 晨間美股/夜盤簡報
            self.scheduler.add_job(
                morning_cog.run_morning_brief,
                trigger="cron",
                day_of_week="mon-fri",
                hour=6,
                minute=30,
                id="morning_brief",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
        else:
            logger.error("MorningBriefCog 未載入，晨間簡報排程未註冊")
```

(d) `on_ready` 的 job 自我修復清單改為：

```python
        for job_id in ("market_scan", "reset_triggers", "daily_report", "night_scan", "morning_brief"):
```

- [ ] **Step 2: 驗證可 import 且全套測試綠**

```powershell
.venv\Scripts\python.exe -c "import bot; print('bot module OK')"
.venv\Scripts\python.exe -m pytest -q
```

Expected: `bot module OK`；全數 passed

- [ ] **Step 3: Commit**

```powershell
git add bot.py
git commit -m "feat: register morning brief cog and 06:30 cron job"
```

---

## Task 10：文件更新、全套驗證、真實數據冒煙、合併推送

**Files:**
- Modify: `docs/ARCHITECTURE.md`

- [ ] **Step 1: 更新 `docs/ARCHITECTURE.md`**
  - 第 2 節模組表加一列（`I 晨間簡報`，比照模組 H 那列的格式）
  - 第 3 節數據源表加 yfinance 美股 + NewsCatcher 兩列（或在既有 yfinance
    列補充美股用途）
  - 第 6 節快取表加一列（晨報結果 / morning_brief.py / `DailyCache` 自訂
    `boundary=time(0,0)`；不論部分降級皆快取）
  - 第 8 節排程加 06:30；表清單加 `morning_brief_subs`
  - 第 10 節測試數更新為實際數字
  - 標題「最後更新」改今天日期，涵蓋模組 A–I

- [ ] **Step 2: 全套測試 + 安全驗收**

```powershell
.venv\Scripts\python.exe -m pytest -q
Select-String -Path services\*.py,cogs\*.py,bot.py -Pattern "place_order|StockOrder"
```

Expected: 全數 passed；Select-String 無實碼命中

- [ ] **Step 3: 真實數據冒煙**（三個新數據源各跑一次，比照這次會話已做過的驗證方式）

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv\Scripts\python.exe -c "import asyncio; from services import us_market; print(asyncio.run(us_market.fetch_us_snapshot()))"
.venv\Scripts\python.exe -c "import asyncio; from services import shioaji_client; print(asyncio.run(shioaji_client.fetch_futures_snapshot()))"
.venv\Scripts\python.exe -c "import asyncio; from services import morning_brief; r = asyncio.run(morning_brief.execute()); print(r.us_indices, r.txf, r.news_text[:100], r.blurb)"
```

Expected: 三個都回傳合理數值、無例外（`morning_brief.execute()` 因為含
NewsCatcher 任務，實測跑一次可能要等 2-15 分鐘）。

- [ ] **Step 4: Commit 文件、合併回 main、推送**

```powershell
git add docs/ARCHITECTURE.md
git commit -m "docs: architecture updates for module I (morning brief)"
git checkout main
git merge feature/morning-brief
.venv\Scripts\python.exe -m pytest -q
git push
```

**push 前務必跟使用者確認，不要自動推送**（沿用模組 H 的既有慣例）。
