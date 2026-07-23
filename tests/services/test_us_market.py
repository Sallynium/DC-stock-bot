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
