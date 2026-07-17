from unittest.mock import AsyncMock

import config
from services import marketaux


async def test_fetch_morning_news_returns_empty_without_key(monkeypatch):
    monkeypatch.setattr(config, "MARKETAUX_API_KEY", "")
    assert await marketaux.fetch_morning_news() == ""


async def test_fetch_morning_news_returns_summary_on_success(monkeypatch):
    monkeypatch.setattr(config, "MARKETAUX_API_KEY", "k")
    monkeypatch.setattr(
        marketaux,
        "_fetch_json",
        AsyncMock(
            return_value={
                "data": [
                    {
                        "title": "台積電Q2淨利大增77%",
                        "description": "AI需求強勁",
                        "entities": [{"sentiment_score": 0.5}, {"sentiment_score": 0.3}],
                    }
                ]
            }
        ),
    )
    result = await marketaux.fetch_morning_news()
    assert "台積電Q2淨利大增77%" in result
    assert "AI需求強勁" in result


async def test_fetch_morning_news_returns_empty_when_fetch_fails(monkeypatch):
    monkeypatch.setattr(config, "MARKETAUX_API_KEY", "k")
    monkeypatch.setattr(marketaux, "_fetch_json", AsyncMock(return_value=None))
    result = await marketaux.fetch_morning_news()
    assert result == ""


def test_build_news_summary_formats_records_with_avg_sentiment():
    records = [
        {
            "title": "台積電Q2淨利大增77%",
            "description": "AI需求強勁",
            "entities": [{"sentiment_score": 0.5}, {"sentiment_score": 0.3}],
        }
    ]
    summary = marketaux.build_news_summary(records)
    assert "台積電Q2淨利大增77%" in summary
    assert "AI需求強勁" in summary
    assert "+0.40" in summary


def test_build_news_summary_empty_records_returns_empty_string():
    assert marketaux.build_news_summary([]) == ""


def test_build_news_summary_skips_records_without_title():
    records = [{"title": "", "description": "no title here"}]
    assert marketaux.build_news_summary(records) == ""
