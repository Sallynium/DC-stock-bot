from datetime import datetime
from unittest.mock import AsyncMock

import config
from services import morning_brief
from services.shioaji_client import Snapshot


def _snapshot(close=44831.0, change_pct=-1.88):
    return Snapshot(
        ticker="TXFR1", close=close, change_pct=change_pct, volume=12858,
        high=45450.0, low=44720.0, buy_price=44831.0, sell_price=44836.0,
        ts=datetime.now(config.TAIPEI_TZ),
    )


async def test_execute_assembles_all_sections_on_full_success(monkeypatch):
    monkeypatch.setattr(
        morning_brief.us_market, "fetch_us_snapshot",
        AsyncMock(return_value={"dow": (44000.0, 1.2), "tsm_adr": (200.0, -3.5)}),
    )
    monkeypatch.setattr(
        morning_brief.shioaji_client, "fetch_futures_snapshot",
        AsyncMock(return_value=_snapshot()),
    )
    monkeypatch.setattr(
        morning_brief.newscatcher, "fetch_morning_news",
        AsyncMock(return_value="- 台積電Q2淨利大增77%"),
    )
    monkeypatch.setattr(
        morning_brief.gemini_ai, "morning_brief",
        AsyncMock(return_value="美股收紅，台指期夜盤走弱，今日開盤可能震盪。"),
    )

    result = await morning_brief.execute()

    assert result.us_indices["dow"] == (44000.0, 1.2)
    assert result.txf.close == 44831.0
    assert "台積電Q2淨利大增77%" in result.news_text
    assert result.blurb.startswith("美股收紅")


async def test_execute_degrades_each_section_independently(monkeypatch):
    monkeypatch.setattr(
        morning_brief.us_market, "fetch_us_snapshot", AsyncMock(return_value={})
    )
    monkeypatch.setattr(
        morning_brief.shioaji_client, "fetch_futures_snapshot", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        morning_brief.newscatcher, "fetch_morning_news", AsyncMock(return_value="")
    )
    monkeypatch.setattr(
        morning_brief.gemini_ai,
        "morning_brief",
        AsyncMock(return_value="⚠️ AI 晨間摘要引擎暫時無法回應，請稍後再試。"),
    )

    result = await morning_brief.execute()

    assert result.us_indices == {}
    assert result.txf is None
    assert result.news_text == ""
    assert result.blurb.startswith("⚠️")


def test_build_context_marks_missing_sections():
    result = morning_brief.MorningBriefResult()
    context = morning_brief._build_context(result)
    assert context.count("暫無法取得") == 3


def test_build_context_includes_available_data():
    result = morning_brief.MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2)},
        txf=_snapshot(),
        news_text="- 測試新聞",
    )
    context = morning_brief._build_context(result)
    assert "道瓊工業指數" in context
    assert "44,000.00" in context
    assert "測試新聞" in context
