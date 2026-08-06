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
        # Shioaji 的 ts 奈秒數實測已是台灣當地時間的數字 (非真 UTC epoch)：
        # 2026-07-16 11:31:00 這組數字本身，用 UTC 解出來剛好就是這組數字。
        ts=1_784_201_460_000_000_000,
    )
    snap = shioaji_client._snapshot_from(raw, "2330")
    assert snap.ticker == "2330"
    assert snap.close == 1000.0
    assert snap.change_pct == 1.52
    assert snap.volume == 25000
    assert snap.buy_price == 999.0
    assert snap.ts.tzinfo is not None  # 已轉為 Asia/Taipei aware datetime
    # 不得再疊加一次 +8 小時 (2026-07-16 台灣本地實測踩過這個雷：顯示會多 8 小時)
    assert (snap.ts.year, snap.ts.month, snap.ts.day) == (2026, 7, 16)
    assert (snap.ts.hour, snap.ts.minute) == (11, 31)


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


async def test_fetch_futures_snapshot_resets_and_retries_once_on_error(monkeypatch):
    # 2026-08-06 生產環境事故：晨報 06:30 排程是當日第一次呼叫 Shioaji，
    # 距離上次登入太久，快取的 session token 在伺服器端過期
    # (shioaji.TokenError: 401 Token is expired)；一般指令/盤中掃描失敗了
    # 很快會自然重試，但晨報一天只跑一次，失敗要等到隔天，故重置後立即
    # 重試一次，不留到下次呼叫才復原。
    class BoomAPI:
        class Contracts:
            class Futures:
                def __getitem__(self, key):
                    raise RuntimeError("connection lost")

            Futures = Futures()

    get_api_mock = AsyncMock(return_value=BoomAPI())
    monkeypatch.setattr(shioaji_client, "_get_api", get_api_mock)
    monkeypatch.setattr(shioaji_client, "_api", BoomAPI())

    result = await shioaji_client.fetch_futures_snapshot()

    assert result is None
    assert shioaji_client._api is None  # _reset() 有真的執行
    assert get_api_mock.await_count == 2  # 失敗一次後有重試一次


async def test_fetch_futures_snapshot_retries_once_after_token_expiry_then_succeeds(monkeypatch):
    raw = SimpleNamespace(
        code="TXFR1",
        close=44013.0,
        change_rate=-1.18,
        total_volume=24866,
        high=44328.0,
        low=43843.0,
        buy_price=44009.0,
        sell_price=44015.0,
        ts=1_784_201_460_000_000_000,
    )

    class BoomAPI:
        class Contracts:
            class Futures:
                TXF = {"TXFR1": SimpleNamespace(code="TXFR1")}

            Futures = Futures()

        @staticmethod
        def snapshots(contracts):
            raise RuntimeError("shioaji.TokenError: StatusCode: 401, Detail: Token is expired")

    class FreshAPI:
        class Contracts:
            class Futures:
                TXF = {"TXFR1": SimpleNamespace(code="TXFR1")}

            Futures = Futures()

        @staticmethod
        def snapshots(contracts):
            return [raw]

    get_api_mock = AsyncMock(side_effect=[BoomAPI(), FreshAPI()])
    monkeypatch.setattr(shioaji_client, "_get_api", get_api_mock)

    snap = await shioaji_client.fetch_futures_snapshot()

    assert snap is not None
    assert snap.close == 44013.0
    assert get_api_mock.await_count == 2
