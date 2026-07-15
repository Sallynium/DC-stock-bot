from datetime import date
from unittest.mock import AsyncMock

import pandas as pd
import pytest

from services import twse
from services.dailycache import DailyCache


@pytest.fixture(autouse=True)
def _fresh_snapshot_cache(monkeypatch):
    # 模組層級的全市場快照快取會跨測試殘留，每個測試都給一份乾淨的
    monkeypatch.setattr(twse, "_snapshot_cache", DailyCache())


async def test_module_imports():
    assert hasattr(twse, "fetch_t86")


async def test_fetch_stock_day_all_parses_close_and_change_pct(monkeypatch):
    payload = [
        {
            "Date": "1150703",
            "Code": "2330",
            "Name": "台積電",
            "TradeVolume": "28112178",
            "TradeValue": "665352110",
            "OpeningPrice": "23.10",
            "HighestPrice": "23.90",
            "LowestPrice": "23.10",
            "ClosingPrice": "23.65",
            "Change": "0.5500",
            "Transaction": "8655",
        },
        {
            "Date": "1150703",
            "Code": "2412",
            "Name": "中華電",
            "TradeVolume": "5000000",
            "TradeValue": "500000000",
            "OpeningPrice": "100.00",
            "HighestPrice": "100.00",
            "LowestPrice": "98.00",
            "ClosingPrice": "99.00",
            "Change": "-1.0000",
            "Transaction": "1000",
        },
    ]
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=payload))

    df = await twse.fetch_stock_day_all()

    assert list(df["stock_id"]) == ["2330", "2412"]
    assert df.iloc[0]["close"] == 23.65
    assert df.iloc[0]["date"] == "2026-07-03"
    # prev_close = 23.65 - 0.55 = 23.10 → change_pct = 0.55 / 23.10 * 100
    assert round(df.iloc[0]["change_pct"], 4) == round(0.55 / 23.10 * 100, 4)
    # 中華電 下跌：prev_close = 99.00 - (-1.00) = 100.00 → change_pct = -1%
    assert round(df.iloc[1]["change_pct"], 4) == -1.0
    assert df.iloc[1]["volume"] == 5000000


async def test_fetch_stock_day_all_empty_on_bad_payload(monkeypatch):
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=None))
    df = await twse.fetch_stock_day_all()
    assert df.empty


async def test_fetch_stock_day_all_caches_same_day(monkeypatch):
    # 同一天重複呼叫只打一次 API：三個 rank 指令共用同一份全市場快照
    payload = [
        {
            "Date": "1150703",
            "Code": "2330",
            "Name": "台積電",
            "TradeVolume": "100",
            "ClosingPrice": "23.65",
            "Change": "0.5500",
        }
    ]
    get_json = AsyncMock(return_value=payload)
    monkeypatch.setattr(twse, "_get_json", get_json)

    first = await twse.fetch_stock_day_all()
    second = await twse.fetch_stock_day_all()

    assert not first.empty
    assert second is first
    get_json.assert_awaited_once()


async def test_fetch_qfiis_parses_ratio_and_shares(monkeypatch):
    payload = {
        "stat": "OK",
        "date": "20260701",
        "fields": [
            "證券代號", "證券名稱", "國際證券編碼", "發行股數",
            "外資及陸資尚可投資股數", "全體外資及陸資持有股數",
            "外資及陸資尚可投資比率", "全體外資及陸資持股比率",
            "外資及陸資共用法令投資上限比率", "陸資法令投資上限比率",
            "與前日異動原因", "最近一次上市公司申報外資及陸資持股異動日期",
        ],
        "data": [
            [
                "1101", "台泥", "TW0001101004", "7,523,181,742",
                "6,531,353,500", "991,828,242", 86.81, 13.18,
                "100.00", "100.00", "", "115/04/28",
            ]
        ],
    }
    monkeypatch.setattr(twse, "_get_json", AsyncMock(return_value=payload))

    df = await twse.fetch_qfiis(date(2026, 7, 1))

    assert df.iloc[0]["stock_id"] == "1101"
    assert df.iloc[0]["shares_outstanding"] == 7523181742
    assert df.iloc[0]["foreign_ratio"] == 13.18


async def test_fetch_qfiis_empty_on_non_trading_day(monkeypatch):
    monkeypatch.setattr(
        twse, "_get_json", AsyncMock(return_value={"stat": "查詢無資料"})
    )
    df = await twse.fetch_qfiis(date(2026, 7, 4))
    assert df.empty


async def test_fetch_qfiis_days_skips_empty_days_until_need_met(monkeypatch):
    monkeypatch.setattr(twse.asyncio, "sleep", AsyncMock())
    call_log = []

    async def fake_fetch_qfiis(day):
        call_log.append(day)
        # 模擬第 2 次探測遇到週末無資料；迴圈在「len(days) >= need 才 break」
        # 且判斷點在呼叫之前，因此空資料必須發生在湊滿 need 之前，
        # 否則測試永遠不會走到「跳過空資料」這個分支。
        if len(call_log) == 2:
            return pd.DataFrame()
        return pd.DataFrame([{"stock_id": "1101", "foreign_ratio": 10.0, "shares_outstanding": 100}])

    monkeypatch.setattr(twse, "fetch_qfiis", fake_fetch_qfiis)

    days = await twse.fetch_qfiis_days(need=2)

    assert len(days) == 2
    assert len(call_log) == 3  # 第 2 次探測到空資料被跳過，第 3 次才補滿第二筆


async def test_collect_days_skips_weekends_without_fetching(monkeypatch):
    sleep_mock = AsyncMock()
    monkeypatch.setattr(twse.asyncio, "sleep", sleep_mock)
    fetched_days = []

    async def fake_fetch(day):
        fetched_days.append(day)
        return pd.DataFrame([{"stock_id": "1101"}])

    # 2026-07-05 是週日：週日/週六都不應發出請求，直接跳到週五 (07-03)
    days = await twse._collect_days(
        fake_fetch, need=2, max_back=20, start=date(2026, 7, 5)
    )

    assert [d.isoformat() for d in fetched_days] == ["2026-07-03", "2026-07-02"]
    assert [d for d, _ in days] == ["2026-07-03", "2026-07-02"]
    assert all(d.weekday() < 5 for d in fetched_days)
    # 收滿 need 即 break，最後一次成功收集後不再多睡禮貌性間隔
    assert sleep_mock.await_count == 1


async def test_get_universe_excludes_etf_and_warrants(monkeypatch):
    monkeypatch.setattr(twse, "_universe_cache", None)
    fake_info = pd.DataFrame(
        [
            {"stock_id": "2330", "stock_name": "台積電", "industry_category": "半導體業"},
            {"stock_id": "0050", "stock_name": "元大台灣50", "industry_category": "ETF"},
            {"stock_id": "2412", "stock_name": "中華電", "industry_category": "通信網路業"},
        ]
    )

    async def fake_fetch_all_stock_info():
        return fake_info

    monkeypatch.setattr(twse.finmind, "fetch_all_stock_info", fake_fetch_all_stock_info)

    universe = await twse.get_universe()

    assert set(universe) == {"2330", "2412"}
    assert universe["2330"] == ("台積電", "半導體業")


async def test_fetch_qfiis_requests_full_market_select_type(monkeypatch):
    # 迴歸保護：MI_QFIIS 不帶 selectType 時證交所只回單一產業分類 (實測 8 檔水泥股)，
    # 必須帶 ALLBUT0999 才是全市場快照
    captured = {}

    async def fake_get_json(url, params=None):
        captured["url"] = url
        captured["params"] = params or {}
        return None

    monkeypatch.setattr(twse, "_get_json", fake_get_json)

    df = await twse.fetch_qfiis(date(2026, 7, 9))

    assert df.empty
    assert captured["params"]["selectType"] == "ALLBUT0999"
