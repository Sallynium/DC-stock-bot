from unittest.mock import AsyncMock, MagicMock, patch

from services import gemini_ai


async def test_analyze_theme_returns_gemini_text():
    fake_response = MagicMock()
    fake_response.text = "資金集體湧入半導體族群。"
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(return_value=fake_response)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("排行榜內容...")

    assert result == "資金集體湧入半導體族群。"


async def test_analyze_theme_returns_warning_on_exception():
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=RuntimeError("boom"))

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("排行榜內容...")

    assert result.startswith("⚠️")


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
