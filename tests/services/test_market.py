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
