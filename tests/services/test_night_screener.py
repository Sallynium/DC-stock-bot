import pandas as pd

from services import night_screener


# ── _merge_days ──────────────────────────────────────────────

def _day(date_str, rows):
    return (date_str, pd.DataFrame(rows))


def test_merge_days_concats_when_dates_align():
    twse_days = [_day("2026-07-09", [{"stock_id": "2330", "foreign_net": 1, "trust_net": 1}])]
    tpex_days = [_day("2026-07-09", [{"stock_id": "3081", "foreign_net": 2, "trust_net": 2}])]
    merged = night_screener._merge_days(twse_days, tpex_days)
    assert merged is not None
    assert merged[0][0] == "2026-07-09"
    assert sorted(merged[0][1]["stock_id"]) == ["2330", "3081"]


def test_merge_days_returns_none_on_date_mismatch():
    twse_days = [_day("2026-07-09", [{"stock_id": "2330", "foreign_net": 1, "trust_net": 1}])]
    tpex_days = [_day("2026-07-08", [{"stock_id": "3081", "foreign_net": 2, "trust_net": 2}])]
    assert night_screener._merge_days(twse_days, tpex_days) is None


# ── _streak_table ────────────────────────────────────────────

def test_streak_table_counts_consecutive_positive_days_from_latest():
    index = pd.Index(["2330", "3081"])
    # 最新在前：2330 投信第 4 天 (往回數) 賣超 → trust_streak=3；外資全正 → 5
    #           3081 投信全正 → 5；外資最新一天賣超 → 0
    flows = [
        (1, 1, -1, 1),
        (1, 1, 1, 1),
        (1, 1, 1, 1),
        (1, -1, 1, 1),
        (1, 1, 1, 1),
    ]
    days = [
        (
            f"2026-07-{9 - i:02d}",
            pd.DataFrame(
                [
                    {"stock_id": "2330", "foreign_net": f30, "trust_net": t30},
                    {"stock_id": "3081", "foreign_net": f81, "trust_net": t81},
                ]
            ),
        )
        for i, (f30, t30, f81, t81) in enumerate(flows)
    ]
    table = night_screener._streak_table(days, index)
    assert table.loc["2330", "foreign_streak"] == 5
    assert table.loc["2330", "trust_streak"] == 3
    assert table.loc["3081", "trust_streak"] == 5
    assert table.loc["3081", "foreign_streak"] == 0
    # trust_net_3d = 最近 3 日投信買超合計
    assert table.loc["2330", "trust_net_3d"] == 3


# ── _revenue_ok ──────────────────────────────────────────────

def _rev(rows):
    return pd.DataFrame(rows, columns=["revenue_year", "revenue_month", "revenue"])


def test_revenue_ok_passes_yoy_over_20_and_positive_mom():
    ok, yoy, mom = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 130.0)])
    )
    assert ok is True
    assert round(yoy, 1) == 30.0
    assert round(mom, 1) == 30.0


def test_revenue_ok_fails_when_yoy_too_low():
    ok, yoy, _ = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 105.0)])
    )
    assert ok is False


def test_revenue_ok_fails_without_same_month_last_year():
    ok, _, _ = night_screener._revenue_ok(_rev([(2026, 5, 100.0), (2026, 6, 130.0)]))
    assert ok is False


# ── 技術面三判定 (以 monkeypatch 鎖定指標輸出，單測判定邏輯) ──

def test_macd_shrinking_requires_negative_and_rising_osc(monkeypatch):
    def fake(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-3.0, -2.0, -1.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", fake)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is True


def test_macd_shrinking_rejects_positive_or_expanding_osc(monkeypatch):
    def positive(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-3.0, -2.0, 0.5]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", positive)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is False

    def expanding(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-1.0, -2.0, -3.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", expanding)
    assert night_screener._macd_shrinking(pd.Series([1.0, 1.0, 1.0])) is False


def test_kd_cross_ok_finds_low_level_cross_within_window(monkeypatch):
    def fake(df, period=9):
        return pd.DataFrame({"k": [10.0, 20.0, 30.0, 40.0], "d": [15.0, 18.0, 25.0, 35.0]})

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    assert night_screener._kd_cross_ok(pd.DataFrame({"x": range(4)})) is True


def test_kd_cross_ok_rejects_high_level_cross(monkeypatch):
    def fake(df, period=9):
        return pd.DataFrame(
            {"k": [60.0, 70.0, 80.0, 90.0], "d": [65.0, 68.0, 75.0, 85.0]}
        )  # 交叉日 D=68 > KD_CEILING

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    assert night_screener._kd_cross_ok(pd.DataFrame({"x": range(4)})) is False


def test_volume_dry_true_only_below_5d_average():
    dry, ratio = night_screener._volume_dry(
        pd.Series([100.0, 100.0, 100.0, 100.0, 100.0, 50.0])
    )
    assert dry is True
    assert round(ratio, 2) == 0.5

    wet, _ = night_screener._volume_dry(
        pd.Series([100.0, 100.0, 100.0, 100.0, 100.0, 150.0])
    )
    assert wet is False
