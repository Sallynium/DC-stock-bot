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
