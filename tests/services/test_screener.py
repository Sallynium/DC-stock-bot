from datetime import date
from unittest.mock import AsyncMock

import pandas as pd

from services import screener


async def test_screen_dividend_uses_universe_name_via_twse(monkeypatch):
    # 年份相對 date.today() 動態計算，避免測試日期寫死導致日後執行時失效
    # (_screen_dividend 的 need_years 是 {this_year-1, ..., this_year-5})
    this_year = date.today().year
    fixture_years = [this_year - i for i in range(1, 6)]

    monkeypatch.setattr(screener, "_screen_cache", screener.DailyCache())
    monkeypatch.setattr(
        screener.twse,
        "get_universe",
        AsyncMock(return_value={"2882": ("國泰金", "金融保險業")}),
    )
    monkeypatch.setattr(
        screener.twse,
        "fetch_per_snapshot",
        AsyncMock(
            return_value=pd.DataFrame(
                [{"stock_id": "2882", "PER": 12.0, "PBR": 1.5, "dividend_yield": 6.5, "date": "2026-07-03"}]
            )
        ),
    )
    monkeypatch.setattr(
        screener.finmind,
        "fetch_dividend",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"year": str(y), "CashEarningsDistribution": 1.0}
                    for y in fixture_years
                ]
            )
        ),
    )
    monkeypatch.setattr(
        screener.finmind,
        "fetch_month_revenue",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"revenue_year": this_year - 1, "revenue_month": 5, "revenue": 200},
                    {"revenue_year": this_year, "revenue_month": 5, "revenue": 250},
                ]
            )
        ),
    )

    result = await screener.run_screen("dividend")

    assert len(result.candidates) == 1
    assert result.candidates[0].name == "國泰金"


def test_cash_dividend_years_survives_nan_cells():
    # 同一年度中一個現金欄位缺值 (NaN)，不應毒化整年加總而丟棄該年度
    div = pd.DataFrame(
        [
            {"year": "2024", "CashEarningsDistribution": 1.5, "CashStatutorySurplus": float("nan")},
            {"year": "2023", "CashEarningsDistribution": float("nan"), "CashStatutorySurplus": float("nan")},
        ]
    )

    years = screener._cash_dividend_years(div)

    assert 2024 in years   # 1.5 + NaN 應算 1.5 > 0，年度成立
    assert 2023 not in years  # 全缺值 → 加總 0，年度不成立
