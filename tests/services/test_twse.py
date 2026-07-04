from unittest.mock import AsyncMock

import pandas as pd

from services import twse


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
