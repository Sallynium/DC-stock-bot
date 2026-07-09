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
