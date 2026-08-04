import asyncio
from unittest.mock import AsyncMock

import pytest

from services import finmind


@pytest.fixture(autouse=True)
def _fresh_http_session(monkeypatch):
    # 模組級共用 session 單例會跨測試殘留 (拿到上一個測試的 mock)，逐測試重置
    monkeypatch.setattr(finmind, "_session", None)


class _TimeoutClientSession:
    """模擬 aiohttp 總逾時：session.get 一被呼叫就拋 asyncio.TimeoutError。"""

    closed = False

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def get(self, *args, **kwargs):
        raise asyncio.TimeoutError


class _FakeResp:
    def __init__(self, status: int) -> None:
        self.status = status

    async def json(self):
        return {"msg": "quota exceeded"}

    def raise_for_status(self):
        pass


class _FakeGetCM:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *args):
        return False


def _session_with_status(status: int, captured_params: dict | None = None):
    class _Session:
        closed = False

        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def get(self, url, params=None, **kwargs):
            if captured_params is not None:
                captured_params.update(params or {})
            return _FakeGetCM(_FakeResp(status))

    return _Session


async def test_request_retries_on_402_quota_exhaustion(monkeypatch):
    # FinMind 免費版配額用盡回 402：屬暫時性限制，應與 429 一樣退避重試，
    # 而不是當成永久錯誤立即回空表 (那會讓日報/分析在整個配額窗口內全滅)
    monkeypatch.setattr(finmind.aiohttp, "ClientSession", _session_with_status(402))
    sleep_mock = AsyncMock()
    monkeypatch.setattr(finmind.asyncio, "sleep", sleep_mock)

    df = await finmind.fetch_daily_price("2330", days=10)

    assert df.empty
    # 走完退避重試，非立即放棄；最後一次失敗後不再退避 (沒有下一次了)
    assert sleep_mock.await_count == finmind.MAX_RETRIES - 1


async def test_request_keeps_empty_data_id_out_of_market_wide_semantics(monkeypatch):
    # 空字串 ticker 仍應把 data_id 帶上 (讓 API 回錯誤)，只有 None 才是全市場查詢
    captured: dict = {}
    monkeypatch.setattr(
        finmind.aiohttp, "ClientSession", _session_with_status(400, captured)
    )
    monkeypatch.setattr(finmind.asyncio, "sleep", AsyncMock())

    df = await finmind.fetch_daily_price("", days=10)

    assert df.empty
    assert captured.get("data_id") == ""  # 有帶參數，不會被升級成全市場查詢


async def test_request_returns_empty_frame_on_timeout(monkeypatch):
    # aiohttp 總逾時拋的是 asyncio.TimeoutError（不是 ClientError 子類），
    # 必須被重試迴圈吸收、最終回空表，而不是炸出去掛死整個 slash command
    monkeypatch.setattr(finmind.aiohttp, "ClientSession", _TimeoutClientSession)
    monkeypatch.setattr(finmind.asyncio, "sleep", AsyncMock())

    df = await finmind.fetch_daily_price("2330", days=10)

    assert df.empty
