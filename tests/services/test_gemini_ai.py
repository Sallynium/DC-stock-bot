import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from google.genai import errors as genai_errors

from services import gemini_ai


async def _hang_forever(*args, **kwargs):
    """模擬 2026-08-26 生產環境事故：generate_content 掛住不回應 (非快速報錯)。

    await 一個永不 resolve 的 Future，讓 asyncio.wait_for 的逾時機制
    透過取消該 Task 來中止它 —— 不依賴 asyncio.sleep，因此不受其他測試
    monkeypatch gemini_ai.asyncio.sleep (加速退避等待) 影響。
    """
    await asyncio.Future()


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


# ── 2026-08-26 事故：generate_content 掛住不回應，超過 Discord 15 分鐘
# webhook token 效期，interaction.followup.send() 最終 401 失敗 ──────────


def test_is_transient_gemini_error_treats_timeout_as_retryable():
    assert gemini_ai._is_transient_gemini_error(TimeoutError()) is True


def test_describe_error_gives_readable_message_for_timeout():
    # str(TimeoutError()) 通常是空字串，光印 exc 會讓 log 看不出原因
    msg = gemini_ai._describe_error(TimeoutError())
    assert "逾時" in msg and str(int(gemini_ai.GEMINI_TIMEOUT_SECONDS)) in msg


async def test_generate_treats_hang_as_transient_and_retries(monkeypatch):
    monkeypatch.setattr(gemini_ai, "GEMINI_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_response = MagicMock()
    fake_response.text = "逾時重試後成功"
    calls = {"n": 0}

    async def hang_once_then_succeed(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            await asyncio.Future()  # 第一次掛住不回應
        return fake_response

    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=hang_once_then_succeed)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("context")

    assert result == "逾時重試後成功"
    assert fake_client.aio.models.generate_content.await_count == 2


async def test_generate_gives_up_after_max_retries_on_persistent_hang(monkeypatch):
    monkeypatch.setattr(gemini_ai, "GEMINI_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=_hang_forever)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.morning_brief("context")

    assert result.startswith("⚠️")
    assert fake_client.aio.models.generate_content.await_count == gemini_ai.GEMINI_MAX_RETRIES


async def test_translate_screen_query_also_bounded_by_timeout(monkeypatch):
    """translate_screen_query 有獨立的重試迴圈 (未共用 _generate)，須各自驗證。"""
    monkeypatch.setattr(gemini_ai, "GEMINI_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(gemini_ai.asyncio, "sleep", AsyncMock())
    fake_client = MagicMock()
    fake_client.aio.models.generate_content = AsyncMock(side_effect=_hang_forever)

    with patch.object(gemini_ai, "_get_client", return_value=fake_client):
        result = await gemini_ai.translate_screen_query("便宜的股票")

    assert result is None
    assert fake_client.aio.models.generate_content.await_count == gemini_ai.GEMINI_MAX_RETRIES
