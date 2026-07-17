from unittest.mock import AsyncMock

import config
from services import newscatcher


async def test_fetch_morning_news_returns_empty_without_key(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "")
    assert await newscatcher.fetch_morning_news("台積電 ADR") == ""


async def test_poll_until_done_returns_data_on_completed(monkeypatch):
    monkeypatch.setattr(newscatcher.asyncio, "sleep", AsyncMock())
    responses = iter(
        [{"status": "fetching"}, {"status": "completed", "job_id": "abc"}]
    )
    monkeypatch.setattr(
        newscatcher, "_get_status", AsyncMock(side_effect=lambda job_id: next(responses))
    )
    result = await newscatcher.poll_until_done("abc", interval=0.01, timeout=1)
    assert result == {"status": "completed", "job_id": "abc"}


async def test_poll_until_done_returns_none_on_failed_status(monkeypatch):
    monkeypatch.setattr(
        newscatcher, "_get_status", AsyncMock(return_value={"status": "failed"})
    )
    result = await newscatcher.poll_until_done("abc", interval=0.01, timeout=1)
    assert result is None


async def test_poll_until_done_times_out(monkeypatch):
    monkeypatch.setattr(newscatcher.asyncio, "sleep", AsyncMock())
    get_status = AsyncMock(return_value={"status": "enriching"})
    monkeypatch.setattr(newscatcher, "_get_status", get_status)
    result = await newscatcher.poll_until_done("abc", interval=1, timeout=3)
    assert result is None
    assert get_status.await_count == 3  # max_attempts = timeout // interval


def test_build_news_summary_formats_records():
    records = [
        {
            "enrichment": {
                "news_headline": "台積電Q2淨利大增77%",
                "key_details": "AI需求強勁",
                "stock_price_change": "-3.5%",
            }
        }
    ]
    summary = newscatcher.build_news_summary(records)
    assert "台積電Q2淨利大增77%" in summary
    assert "AI需求強勁" in summary
    assert "-3.5%" in summary


def test_build_news_summary_empty_records_returns_empty_string():
    assert newscatcher.build_news_summary([]) == ""


async def test_fetch_morning_news_full_pipeline(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "k")
    monkeypatch.setattr(newscatcher, "submit_job", AsyncMock(return_value="job1"))
    monkeypatch.setattr(
        newscatcher, "poll_until_done", AsyncMock(return_value={"status": "completed"})
    )
    monkeypatch.setattr(
        newscatcher,
        "fetch_results",
        AsyncMock(return_value=[{"enrichment": {"news_headline": "測試新聞"}}]),
    )
    result = await newscatcher.fetch_morning_news("台積電 ADR")
    assert "測試新聞" in result


async def test_fetch_morning_news_returns_empty_when_submit_fails(monkeypatch):
    monkeypatch.setattr(config, "NEWSCATCHER_API_KEY", "k")
    monkeypatch.setattr(newscatcher, "submit_job", AsyncMock(return_value=None))
    result = await newscatcher.fetch_morning_news("台積電 ADR")
    assert result == ""
