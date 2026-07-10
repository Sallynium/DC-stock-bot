from unittest.mock import AsyncMock

import pandas as pd
import pytest

from services import finmind, nl_screener, twse
from services.nl_screener import Condition, QueryParseError, ScreenQuery


# ── parse_query ─────────────────────────────────────────────────


def _raw(filters=None, sort=None, **extra):
    raw = {
        "filters": filters or [],
        "sort": sort or {"factor": "foreign_trust_gap_lots", "direction": "desc"},
        "interpretation": "測試解讀",
        "unsupported": [],
    }
    raw.update(extra)
    return raw


def test_parse_valid_query_coerces_number_value():
    q = nl_screener.parse_query(
        _raw(filters=[{"factor": "foreign_net_lots", "op": ">", "value": "1,000"}])
    )
    assert q.filters == (Condition("foreign_net_lots", ">", 1000.0),)
    assert q.sort_factor == "foreign_trust_gap_lots"
    assert q.sort_desc is True
    assert q.t86_days == 1


def test_parse_bool_and_string_values():
    q = nl_screener.parse_query(
        _raw(
            filters=[
                {"factor": "ma_bullish", "op": "==", "value": "true"},
                {"factor": "industry", "op": "==", "value": "半導體業"},
            ]
        )
    )
    assert q.filters[0].value is True
    assert q.filters[1].value == "半導體業"


def test_parse_t86_days_clamped_to_window():
    assert nl_screener.parse_query(_raw(t86_days=99)).t86_days == 5
    assert nl_screener.parse_query(_raw(t86_days=0)).t86_days == 1


def test_parse_rejects_unknown_factor():
    with pytest.raises(QueryParseError):
        nl_screener.parse_query(
            _raw(filters=[{"factor": "advisor_net", "op": ">", "value": "0"}])
        )


def test_parse_rejects_missing_sort():
    with pytest.raises(QueryParseError):
        nl_screener.parse_query({"filters": [], "interpretation": "x"})


def test_parse_rejects_ordering_op_on_string_factor():
    with pytest.raises(QueryParseError):
        nl_screener.parse_query(
            _raw(filters=[{"factor": "industry", "op": ">", "value": "半導體業"}])
        )


def test_parse_rejects_non_numeric_value_for_number_factor():
    with pytest.raises(QueryParseError):
        nl_screener.parse_query(
            _raw(filters=[{"factor": "per", "op": "<", "value": "很便宜"}])
        )


# ── execute (合成數據) ───────────────────────────────────────────

UNIVERSE = {
    "1111": ("甲公司", "產業A"),
    "2222": ("乙公司", "產業B"),
    "3333": ("丙公司", "產業A"),
}


def _day_all() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "stock_id": ["1111", "2222", "3333", "9999"],  # 9999 不在股票池
            "name": ["甲", "乙", "丙", "ETF"],
            "close": [100.0, 50.0, 20.0, 10.0],
            "change_pct": [2.0, -1.0, 5.0, 0.0],
            "volume": [3_000_000, 2_000_000, 1_000_000, 500_000],
            "date": ["2026-07-10"] * 4,
        }
    )


def _t86_frame(foreign: dict[str, float], trust: dict[str, float]) -> pd.DataFrame:
    tickers = sorted(set(foreign) | set(trust))
    return pd.DataFrame(
        {
            "stock_id": tickers,
            "foreign_net": [foreign.get(t, 0) for t in tickers],
            "trust_net": [trust.get(t, 0) for t in tickers],
        }
    )


@pytest.fixture()
def base_sources(monkeypatch):
    monkeypatch.setattr(twse, "get_universe", AsyncMock(return_value=UNIVERSE))
    monkeypatch.setattr(twse, "fetch_stock_day_all", AsyncMock(return_value=_day_all()))
    # t86/bwibbu 一律會被抓 (決選 context 基本盤)；預設給空 → 視為 enrichment 軟失敗
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=[]))
    monkeypatch.setattr(twse, "fetch_per_snapshot", AsyncMock(return_value=pd.DataFrame()))


def _query(filters=(), sort="foreign_trust_gap_lots", desc=True, t86_days=1):
    return ScreenQuery(
        filters=tuple(filters),
        sort_factor=sort,
        sort_desc=desc,
        t86_days=t86_days,
        interpretation="測試",
        unsupported=(),
    )


async def test_execute_sorts_by_foreign_trust_gap(base_sources, monkeypatch):
    day1 = _t86_frame(
        foreign={"1111": 5_000_000, "2222": 1_000_000, "3333": -2_000_000},
        trust={"1111": 1_000_000, "2222": 900_000, "3333": 1_000_000},
    )
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=[("2026-07-10", day1)]))

    outcome = await nl_screener.execute(_query())

    assert outcome.data_date == "2026-07-10"
    assert outcome.passed == 3
    # gap: 1111=4000張, 3333=3000張, 2222=100張
    assert [c.ticker for c in outcome.candidates] == ["1111", "3333", "2222"]
    assert outcome.candidates[0].name == "甲公司"
    assert any("差距" in f for f in outcome.candidates[0].facts)


async def test_execute_snapshot_filter_excludes(base_sources, monkeypatch):
    day1 = _t86_frame(
        foreign={"1111": 5_000_000, "2222": 1_000_000, "3333": -2_000_000},
        trust={"1111": 1_000_000, "2222": 900_000, "3333": 1_000_000},
    )
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=[("2026-07-10", day1)]))

    outcome = await nl_screener.execute(
        _query(filters=[Condition("foreign_net_lots", ">", 0)])
    )

    assert outcome.passed == 2
    assert {c.ticker for c in outcome.candidates} == {"1111", "2222"}


async def test_execute_accumulates_t86_days(base_sources, monkeypatch):
    days = [
        ("2026-07-10", _t86_frame(foreign={"1111": 1_000_000}, trust={"1111": 0})),
        ("2026-07-09", _t86_frame(foreign={"1111": 2_000_000}, trust={"1111": 0})),
    ]
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=days))

    outcome = await nl_screener.execute(_query(sort="foreign_net_lots", t86_days=2))

    top = outcome.candidates[0]
    assert top.ticker == "1111"
    assert any("3,000" in f for f in top.facts)  # 兩日累計 3000 張


async def test_execute_buy_streak_needs_full_window(base_sources, monkeypatch):
    # streak 因子需要 5 個交易日；只給 3 天 → 數據不足視為失敗
    days = [("d", _t86_frame(foreign={"1111": 1}, trust={}))] * 3
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=days))

    outcome = await nl_screener.execute(_query(sort="foreign_buy_streak"))

    assert outcome.data_date == ""


async def test_execute_buy_streak_counts_consecutive_days(base_sources, monkeypatch):
    # 1111 連 5 日買超；2222 最近一日賣超 → streak 0；3333 連 2 日
    frames = []
    for i in range(5):
        frames.append(
            (
                f"2026-07-{10 - i:02d}",
                _t86_frame(
                    foreign={
                        "1111": 1_000_000,
                        "2222": -1 if i == 0 else 1_000_000,
                        "3333": 1_000_000 if i < 2 else -5,
                    },
                    trust={},
                ),
            )
        )
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=frames))

    outcome = await nl_screener.execute(_query(sort="foreign_buy_streak"))

    by_ticker = {c.ticker: c for c in outcome.candidates}
    assert [c.ticker for c in outcome.candidates][0] == "1111"
    assert any("：5" in f for f in by_ticker["1111"].facts)
    assert any("：2" in f for f in by_ticker["3333"].facts)
    assert any("：0" in f for f in by_ticker["2222"].facts)


async def test_execute_industry_filter(base_sources):
    outcome = await nl_screener.execute(
        _query(filters=[Condition("industry", "==", "產業A")], sort="volume_lots")
    )
    assert {c.ticker for c in outcome.candidates} == {"1111", "3333"}


async def test_execute_deep_sort_uses_finmind_and_notes_limit(base_sources, monkeypatch):
    def _price(volumes: list[float]) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": [f"2026-06-{i + 1:02d}" for i in range(len(volumes))],
                "close": [10.0] * len(volumes),
                "volume": volumes,
            }
        )

    prices = {
        "1111": _price([100] * 5 + [500]),   # 量比 5
        "2222": _price([100] * 5 + [200]),   # 量比 2
        "3333": _price([100] * 3),           # 數據不足 → NaN 出局
    }

    async def fake_price(ticker: str, days: int = 90):
        return prices[ticker]

    monkeypatch.setattr(finmind, "fetch_daily_price", fake_price)

    outcome = await nl_screener.execute(_query(sort="volume_ratio_5d"))

    assert "前 30 檔" in outcome.deep_note
    assert [c.ticker for c in outcome.candidates] == ["1111", "2222"]
    assert outcome.passed == 2


async def test_execute_reports_source_failure(base_sources, monkeypatch):
    monkeypatch.setattr(twse, "get_universe", AsyncMock(return_value={}))

    outcome = await nl_screener.execute(_query(sort="volume_lots"))

    assert outcome.data_date == ""
    assert outcome.candidates == []


async def test_enrichment_failure_does_not_fail_query(base_sources):
    # 條件沒用到法人/估值 → t86/bwibbu 抓不到只略過附加數據，查詢照常成功
    outcome = await nl_screener.execute(_query(sort="volume_lots"))

    assert outcome.data_date == "2026-07-10"
    assert [c.ticker for c in outcome.candidates] == ["1111", "2222", "3333"]


async def test_facts_include_enrichment_bundle(base_sources, monkeypatch):
    day1 = _t86_frame(foreign={"1111": 2_000_000}, trust={"1111": 500_000})
    monkeypatch.setattr(twse, "fetch_t86_days", AsyncMock(return_value=[("2026-07-10", day1)]))
    bw = pd.DataFrame(
        {"stock_id": ["1111"], "PER": [10.0], "PBR": [1.0], "dividend_yield": [6.0]}
    )
    monkeypatch.setattr(twse, "fetch_per_snapshot", AsyncMock(return_value=bw))

    outcome = await nl_screener.execute(_query(sort="volume_lots"))

    facts = "；".join(outcome.candidates[0].facts)  # 1111 為成交量最大
    assert "外資買賣超" in facts
    assert "本益比" in facts
    assert "殖利率" in facts


# ── registry 一致性 ──────────────────────────────────────────────


def test_translation_schema_enum_matches_registry():
    from services import gemini_ai

    schema = gemini_ai._screen_query_schema()
    filter_enum = set(schema.properties["filters"].items.properties["factor"].enum)
    sort_enum = set(schema.properties["sort"].properties["factor"].enum)
    assert filter_enum == set(nl_screener.FACTORS)
    assert sort_enum == set(nl_screener.FACTORS)


def test_factor_menu_lists_every_factor():
    menu = nl_screener.factor_menu()
    for spec in nl_screener.FACTORS.values():
        assert spec.description in menu


def test_translation_prompt_examples_use_valid_factors():
    # few-shot 範例裡引用的因子名必須全部存在於 registry (防兩處漂移)
    import re

    from services import gemini_ai

    prompt = gemini_ai._translation_system_prompt()
    factors_in_examples = re.findall(r'"factor":\s*"([a-z0-9_]+)"', prompt)
    assert factors_in_examples  # 範例必須存在
    for factor in factors_in_examples:
        assert factor in nl_screener.FACTORS
