from unittest.mock import AsyncMock, MagicMock, patch

from google.genai import errors as genai_errors

from services import gemini_ai


def _server_error(message="high demand"):
    return genai_errors.ServerError(
        503, {"error": {"message": message, "status": "UNAVAILABLE"}}
    )


def _client_error(code, message="bad"):
    return genai_errors.ClientError(code, {"error": {"message": message, "status": "ERR"}})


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


async def test_morning_brief_retries_on_transient_server_error_then_succeeds(monkeypatch):
    # 2026-08-04 生產環境事故：Gemini 503 UNAVAILABLE (暫時性流量尖峰)，
    # 原本單試一次就放棄，導致當天晨報 AI 摘要區塊整個降級
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_response = MagicMock()
    fake_response.text = "重試後成功的摘要"
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(
        side_effect=[_server_error(), fake_response]
    )

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("context")

    assert result == "重試後成功的摘要"
    assert fake_client.aio.models.generate_content.await_count == 2


async def test_morning_brief_gives_up_after_max_retries_on_persistent_server_error(monkeypatch):
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=_server_error())

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("context")

    assert result.startswith("⚠️")
    assert fake_client.aio.models.generate_content.await_count == gemini_ai.GEMINI_MAX_RETRIES


async def test_analyze_theme_does_not_retry_on_non_retryable_client_error(monkeypatch):
    sleep_mock = AsyncMock()
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", sleep_mock)
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(
        side_effect=_client_error(404, "model not found")
    )

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("context")

    assert result.startswith("⚠️")
    sleep_mock.assert_not_awaited()
    assert fake_client.aio.models.generate_content.await_count == 1


async def test_analyze_theme_retries_on_429_rate_limit(monkeypatch):
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_response = MagicMock()
    fake_response.text = "重試後成功"
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(
        side_effect=[_client_error(429, "rate limited"), fake_response]
    )

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.analyze_theme("context")

    assert result == "重試後成功"
    assert fake_client.aio.models.generate_content.await_count == 2


async def test_translate_screen_query_retries_on_transient_error_then_succeeds(monkeypatch):
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_response = MagicMock()
    fake_response.text = (
        '{"filters": [], "sort": {"factor": "close", "direction": "desc"}, '
        '"interpretation": "test", "unsupported": []}'
    )
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(
        side_effect=[_server_error(), fake_response]
    )

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.translate_screen_query("便宜的股票")

    assert result is not None
    assert result["interpretation"] == "test"
    assert fake_client.aio.models.generate_content.await_count == 2


async def test_translate_screen_query_returns_none_after_max_retries(monkeypatch):
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=_server_error())

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.translate_screen_query("便宜的股票")

    assert result is None
    assert fake_client.aio.models.generate_content.await_count == gemini_ai.GEMINI_MAX_RETRIES
