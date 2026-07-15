from types import SimpleNamespace
from unittest.mock import AsyncMock

from discord import app_commands

from cogs import screener
from services.screener import Candidate, ScreenResult


def _result():
    return ScreenResult(
        "value", "2026-07-10", 42,
        [Candidate("2330", "台積電", 9.5, ["本益比 12"])],
    )


def _fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


async def test_filter_sends_error_text_when_pick_three_fails(monkeypatch):
    monkeypatch.setattr(screener.screener, "run_screen", AsyncMock(return_value=_result()))
    monkeypatch.setattr(
        screener.gemini_ai,
        "pick_three",
        AsyncMock(return_value="⚠️ AI 決選引擎暫時無法回應，請稍後再試。"),
    )

    interaction = _fake_interaction()
    cog = screener.ScreenerCog(bot=None)
    choice = app_commands.Choice(name="價值投資", value="value")
    await screener.ScreenerCog.filter_stocks.callback(cog, interaction, choice)

    call = interaction.followup.send.await_args
    assert "embed" not in call.kwargs  # 失敗不得包進成功樣式的結果 Embed
    assert call.args[0].startswith("⚠️")
