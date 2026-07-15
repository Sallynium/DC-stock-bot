from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs import rank


def _fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


async def test_theme_button_sends_error_text_when_analysis_fails(monkeypatch):
    monkeypatch.setattr(
        rank.gemini_ai,
        "analyze_theme",
        AsyncMock(return_value="⚠️ AI 解析引擎暫時無法回應，請稍後再試。"),
    )

    view = rank.RankThemeView("測試排行", "context")
    button = view.children[0]
    interaction = _fake_interaction()
    await button.callback(interaction)

    call = interaction.followup.send.await_args
    assert "embed" not in call.kwargs  # 失敗不得包進成功樣式的結果 Embed
    assert call.args[0].startswith("⚠️")
    assert view._analysis is None  # 失敗不記憶化，允許重試
