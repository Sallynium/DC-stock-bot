import asyncio
from unittest.mock import AsyncMock

from services import finmind


class _TimeoutClientSession:
    """模擬 aiohttp 總逾時：session.get 一被呼叫就拋 asyncio.TimeoutError。"""

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def get(self, *args, **kwargs):
        raise asyncio.TimeoutError


async def test_request_returns_empty_frame_on_timeout(monkeypatch):
    # aiohttp 總逾時拋的是 asyncio.TimeoutError（不是 ClientError 子類），
    # 必須被重試迴圈吸收、最終回空表，而不是炸出去掛死整個 slash command
    monkeypatch.setattr(finmind.aiohttp, "ClientSession", _TimeoutClientSession)
    monkeypatch.setattr(finmind.asyncio, "sleep", AsyncMock())

    df = await finmind.fetch_daily_price("2330", days=10)

    assert df.empty
