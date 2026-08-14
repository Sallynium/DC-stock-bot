from unittest.mock import AsyncMock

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


# ── _merge_quotes ────────────────────────────────────────────

def _quote(stock_id, close=50.0, volume=1_000_000, turnover=5e7, change_pct=1.0):
    return {
        "stock_id": stock_id,
        "name": f"股{stock_id}",
        "close": close,
        "change_pct": change_pct,
        "volume": volume,
        "turnover": turnover,
        "date": "2026-07-09",
    }


def test_merge_quotes_indexes_by_stock_id_across_markets():
    q = night_screener._merge_quotes(
        pd.DataFrame([_quote("2330")]), pd.DataFrame([_quote("3081")])
    )
    assert sorted(q.index) == ["2330", "3081"]
    assert q.loc["2330", "close"] == 50.0


def test_merge_quotes_handles_empty_side():
    q = night_screener._merge_quotes(pd.DataFrame([_quote("2330")]), pd.DataFrame())
    assert list(q.index) == ["2330"]
    assert night_screener._merge_quotes(pd.DataFrame(), pd.DataFrame()).empty


# ── _institutional_table ─────────────────────────────────────

def test_institutional_table_scores_net_and_buy_days_not_just_streaks():
    index = pd.Index(["2330", "3081"])
    # 最新在前。2330：投信第 4 天賣超 → streak=3，但 5 日淨買超仍為正；
    #           3081：投信全買 → 各項滿分。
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
    table = night_screener._institutional_table(days, index)

    assert table.loc["2330", "trust_streak"] == 3
    assert table.loc["2330", "trust_5d"] == 3  # 4 買 1 賣
    assert table.loc["2330", "trust_days3"] == 3
    # 2330 外資最新一天賣超 → streak 斷，但 5 日淨額仍正 → 仍拿得到分數
    assert table.loc["3081", "foreign_streak"] == 0
    assert table.loc["3081", "foreign_5d"] == 3
    # inst_gate = 投信5日(2) + 投信3日≥2(2) + 外資5日(1) + 外資3日≥2(1)
    assert table.loc["2330", "inst_gate"] == 6


def test_institutional_gate_admits_non_consecutive_buying():
    """舊版硬條件 (投信連 3 買) 會擋掉的「買買停買」型態，新版應放行。"""
    index = pd.Index(["1234"])
    flows = [1, -1, 1, 1, 1]  # 最新在前：第 2 天賣超 → 連買 streak 僅 1
    days = [
        (f"2026-07-{9 - i:02d}", pd.DataFrame([{"stock_id": "1234", "foreign_net": 0, "trust_net": t}]))
        for i, t in enumerate(flows)
    ]
    table = night_screener._institutional_table(days, index)
    assert table.loc["1234", "trust_streak"] == 1  # 舊版會被擋掉
    assert table.loc["1234", "inst_gate"] >= night_screener.INST_GATE  # 新版放行


# ── _revenue_ok ──────────────────────────────────────────────

def _rev(rows):
    return pd.DataFrame(rows, columns=["revenue_year", "revenue_month", "revenue"])


def test_revenue_ok_passes_at_relaxed_yoy_gate():
    ok, yoy, mom = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 115.0)])
    )
    assert ok is True  # YoY 15% —— 舊版 20% 門檻會擋掉
    assert round(yoy, 1) == 15.0


def test_revenue_ok_no_longer_rejects_negative_mom():
    """季節性衰退 (如農曆春節月) 不應淘汰，只反映在分數上。"""
    ok, yoy, mom = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 200.0), (2026, 6, 130.0)])
    )
    assert ok is True
    assert round(yoy, 1) == 30.0
    assert mom < 0


def test_revenue_ok_fails_below_gate():
    ok, _, _ = night_screener._revenue_ok(
        _rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 105.0)])
    )
    assert ok is False


def test_revenue_ok_fails_without_same_month_last_year():
    ok, _, _ = night_screener._revenue_ok(_rev([(2026, 5, 100.0), (2026, 6, 130.0)]))
    assert ok is False


# ── 技術面判定 ────────────────────────────────────────────────

def test_macd_improving_tracks_momentum_regardless_of_sign(monkeypatch):
    def rising(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-3.0, -1.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", rising)
    ok, osc, prev = night_screener._macd_improving(pd.Series([1.0, 1.0]))
    assert ok is True and osc == -1.0 and prev == -3.0

    def falling(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [-1.0, -3.0]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", falling)
    ok, _, _ = night_screener._macd_improving(pd.Series([1.0, 1.0]))
    assert ok is False


def test_macd_improving_accepts_positive_osc(monkeypatch):
    """舊版要求 OSC < 0，與新增的『站上 MA20』護欄互斥，新版不再限制正負。"""
    def fake(closes, **kw):
        return pd.DataFrame({"dif": 0.0, "macd": 0.0, "osc": [0.5, 1.5]})

    monkeypatch.setattr(night_screener.indicators, "macd_series", fake)
    ok, _, _ = night_screener._macd_improving(pd.Series([1.0, 1.0]))
    assert ok is True


def test_kd_ok_reports_cross_but_gates_only_on_k_above_d(monkeypatch):
    def fake(df, period=9):
        return pd.DataFrame({"k": [10.0, 20.0, 30.0, 40.0], "d": [15.0, 18.0, 25.0, 35.0]})

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    ok, crossed, k, d = night_screener._kd_ok(pd.DataFrame({"x": range(4)}))
    assert ok is True and crossed is True


def test_kd_ok_accepts_high_level_cross(monkeypatch):
    """舊版要求交叉日 D ≤ 55，會排除已轉強標的；新版僅以 K > D 計分。"""
    def fake(df, period=9):
        return pd.DataFrame({"k": [60.0, 70.0, 80.0, 90.0], "d": [65.0, 68.0, 75.0, 85.0]})

    monkeypatch.setattr(night_screener.indicators, "kd_series", fake)
    ok, crossed, _, _ = night_screener._kd_ok(pd.DataFrame({"x": range(4)}))
    assert ok is True and crossed is True


def test_volume_dry_requires_band_not_merely_below_average():
    base = [100.0] * 5
    dry, ratio = night_screener._volume_dry(pd.Series(base + [60.0]))
    assert dry is True and round(ratio, 2) == 0.6

    # 0.95：有低於均量但幾乎沒縮 —— 舊版會誤判為窒息量
    barely, _ = night_screener._volume_dry(pd.Series(base + [95.0]))
    assert barely is False

    # 0.2：失量，無人接手，不是蓄勢
    collapsed, _ = night_screener._volume_dry(pd.Series(base + [20.0]))
    assert collapsed is False


# ── _technical_verdict (趨勢護欄 + 三選二) ────────────────────

def _price(closes, volumes=None, data_date="2026-07-09"):
    n = len(closes)
    # 真實 ISO 日期序列：_technical_verdict 以 sort_values("date") 定序，
    # 用假字串會排錯位置 (數字開頭的日期字典序小於字母)
    dates = [
        d.date().isoformat()
        for d in pd.date_range(end=data_date, periods=n, freq="D")
    ]
    vols = volumes or ([1000.0] * (n - 1) + [600.0])
    return pd.DataFrame(
        {
            "date": dates,
            "close": closes,
            "high": [c + 1 for c in closes],
            "low": [c - 1 for c in closes],
            "volume": vols,
        }
    )


def test_technical_verdict_passes_uptrend_with_two_hits():
    verdict, tech = night_screener._technical_verdict(
        _price([float(100 + i) for i in range(60)]), "2026-07-09"
    )
    assert verdict == "pass"
    assert tech["ma20"] > tech["ma60"]
    assert tech["close"] > tech["ma20"]


def test_technical_verdict_rejects_below_ma20_downtrend():
    """舊策略最危險的型態：一路下跌、量縮、KD 低檔 —— 新版由趨勢護欄擋下。"""
    verdict, _ = night_screener._technical_verdict(
        _price([float(200 - i) for i in range(60)]), "2026-07-09"
    )
    assert verdict == "fail"


def test_technical_verdict_flags_date_mismatch():
    verdict, _ = night_screener._technical_verdict(
        _price([float(100 + i) for i in range(60)]), "2026-07-10"
    )
    assert verdict == "mismatch"


def test_technical_verdict_needs_minimum_history():
    verdict, _ = night_screener._technical_verdict(
        _price([float(100 + i) for i in range(30)]), "2026-07-09"
    )
    assert verdict == "fail"


# ── _score ───────────────────────────────────────────────────

def _row(trust_5d=1000.0, foreign_5d=1000.0, trust_days3=3, foreign_days3=3):
    return pd.Series(
        {
            "trust_5d": trust_5d,
            "foreign_5d": foreign_5d,
            "trust_days3": trust_days3,
            "foreign_days3": foreign_days3,
        }
    )


def _tech(**over):
    base = {
        "close": 50.0, "ma20": 48.0, "ma60": 45.0,
        "vol_dry": True, "vol_ratio": 0.6,
        "macd_ok": True, "osc": -0.5, "osc_prev": -1.2,
        "kd_ok": True, "kd_crossed": True, "k": 42.0, "d": 40.0,
        "gain20": 10.0,
    }
    base.update(over)
    return base


def test_score_reaches_100_when_everything_aligns():
    assert night_screener._score(_row(), yoy=30.0, mom=10.0, tech=_tech()) == 100.0


def test_score_penalises_overbought_run():
    clean = night_screener._score(_row(), 30.0, 10.0, _tech())
    hot = night_screener._score(_row(), 30.0, 10.0, _tech(gain20=40.0))
    assert hot == clean + night_screener.P_OVERBOUGHT


def test_score_partial_signals_land_between_gate_and_top():
    score = night_screener._score(
        _row(foreign_5d=-500.0, foreign_days3=0),
        yoy=15.0, mom=-2.0, tech=_tech(macd_ok=False, vol_dry=False, ma60=50.0),
    )
    # 營收10 + 投信15 + 投信3日10 + MA20 10 + KD 5 = 50
    assert score == 50.0


# ── execute() 整合 ───────────────────────────────────────────

def _five_days(rows_fn):
    return [(f"2026-07-{9 - i:02d}", pd.DataFrame(rows_fn())) for i in range(5)]


def _patch_sources(monkeypatch, *, universe, twse_rows, tpex_rows, quotes=None):
    monkeypatch.setattr(
        night_screener.twse, "get_universe", AsyncMock(return_value=universe)
    )
    monkeypatch.setattr(
        night_screener.twse, "fetch_t86_days", AsyncMock(return_value=_five_days(twse_rows))
    )
    monkeypatch.setattr(
        night_screener.tpex, "fetch_inst_days", AsyncMock(return_value=_five_days(tpex_rows))
    )
    quotes = quotes if quotes is not None else [_quote(s) for s in universe]
    monkeypatch.setattr(
        night_screener.twse,
        "fetch_stock_day_all",
        AsyncMock(return_value=pd.DataFrame(quotes)),
    )
    monkeypatch.setattr(
        night_screener.tpex, "fetch_daily_quotes", AsyncMock(return_value=pd.DataFrame())
    )


def _patch_deep(monkeypatch, verdict="pass", tech=None):
    monkeypatch.setattr(
        night_screener.finmind,
        "fetch_month_revenue",
        AsyncMock(return_value=_rev([(2025, 6, 100.0), (2026, 5, 100.0), (2026, 6, 130.0)])),
    )
    monkeypatch.setattr(
        night_screener.finmind, "fetch_daily_price", AsyncMock(return_value=pd.DataFrame({"x": [1]}))
    )
    monkeypatch.setattr(
        night_screener, "_technical_verdict", lambda price, d: (verdict, tech or _tech())
    )


async def test_execute_scores_and_ranks_candidates(monkeypatch):
    universe = {"2330": ("台積電", "半導體業"), "3081": ("聯亞", "光電業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [
            {"stock_id": "2330", "foreign_net": 1000.0, "trust_net": 1000.0},
            {"stock_id": "3081", "foreign_net": 1000.0, "trust_net": 2000.0},
        ],
        tpex_rows=lambda: [],
    )
    _patch_deep(monkeypatch)

    result = await night_screener.execute()

    assert result.data_date == "2026-07-09"
    assert result.liquid_passed == 2
    assert result.inst_passed == 2
    assert len(result.candidates) == 2
    assert all(c.score >= night_screener.SCORE_GATE for c in result.candidates)
    assert result.candidates[0].score >= result.candidates[1].score
    assert any("零股" in f for f in result.candidates[0].facts)


async def test_execute_ranking_normalises_by_volume_so_large_caps_dont_dominate(monkeypatch):
    """權值股絕對買超碾壓中小型股，但相對強度應讓中小型股勝出。"""
    universe = {"2330": ("台積電", "半導體業"), "3081": ("聯亞", "光電業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        # 2330 買超 100 倍於 3081，但成交量是 1000 倍 → 相對強度較弱
        twse_rows=lambda: [
            {"stock_id": "2330", "foreign_net": 100_000.0, "trust_net": 100_000.0},
            {"stock_id": "3081", "foreign_net": 1_000.0, "trust_net": 1_000.0},
        ],
        tpex_rows=lambda: [],
        quotes=[
            _quote("2330", close=1400.0, volume=100_000_000),
            _quote("3081", close=80.0, volume=100_000),
        ],
    )
    _patch_deep(monkeypatch)

    result = await night_screener.execute()
    assert [c.ticker for c in result.candidates][0] == "3081"


async def test_execute_excludes_illiquid_and_crashing_stocks(monkeypatch):
    universe = {"1111": ("冷門股", "其他"), "2222": ("重挫股", "其他"), "3333": ("正常股", "其他")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [
            {"stock_id": s, "foreign_net": 1000.0, "trust_net": 1000.0} for s in universe
        ],
        tpex_rows=lambda: [],
        quotes=[
            _quote("1111", turnover=1_000_000),      # 流動性不足
            _quote("2222", change_pct=-8.0),         # 當日重挫
            _quote("3333"),
        ],
    )
    _patch_deep(monkeypatch)

    result = await night_screener.execute()
    assert result.liquid_passed == 1
    assert [c.ticker for c in result.candidates] == ["3333"]


async def test_execute_reports_near_misses_without_promoting_them(monkeypatch):
    universe = {"3081": ("聯亞", "光電業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [{"stock_id": "3081", "foreign_net": -1.0, "trust_net": 1000.0}],
        tpex_rows=lambda: [],
    )
    # 低分組合：營收剛過門檻、趨勢與技術面多半不成立
    _patch_deep(
        monkeypatch,
        tech=_tech(ma60=60.0, macd_ok=False, vol_dry=False, kd_ok=False),
    )
    monkeypatch.setattr(
        night_screener.finmind,
        "fetch_month_revenue",
        AsyncMock(return_value=_rev([(2025, 6, 100.0), (2026, 5, 200.0), (2026, 6, 115.0)])),
    )

    result = await night_screener.execute()

    assert result.candidates == []           # 未達門檻不列為推薦
    assert len(result.near_misses) == 1      # 但仍照實揭露最接近的標的
    assert result.near_misses[0].score < night_screener.SCORE_GATE


async def test_execute_anomaly_when_days_insufficient(monkeypatch):
    universe = {"2330": ("台積電", "半導體業")}
    monkeypatch.setattr(night_screener.twse, "get_universe", AsyncMock(return_value=universe))
    monkeypatch.setattr(night_screener.twse, "fetch_t86_days", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        night_screener.tpex,
        "fetch_inst_days",
        AsyncMock(return_value=_five_days(lambda: [{"stock_id": "3081", "foreign_net": 1.0, "trust_net": 1.0}])),
    )
    monkeypatch.setattr(
        night_screener.twse, "fetch_stock_day_all", AsyncMock(return_value=pd.DataFrame())
    )
    monkeypatch.setattr(
        night_screener.tpex, "fetch_daily_quotes", AsyncMock(return_value=pd.DataFrame())
    )

    result = await night_screener.execute()

    assert result.data_date == ""  # 湊不滿 5 日 = 數據源異常


async def test_execute_anomaly_when_quotes_unavailable(monkeypatch):
    """沒有行情快照就套不了流動性護欄，寧可回報異常也不放行未過濾清單。"""
    universe = {"2330": ("台積電", "半導體業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [{"stock_id": "2330", "foreign_net": 1000.0, "trust_net": 1000.0}],
        tpex_rows=lambda: [],
        quotes=[],
    )

    result = await night_screener.execute()
    assert result.data_date == ""


async def test_execute_anomaly_when_all_deep_checks_mismatch(monkeypatch):
    universe = {"2330": ("台積電", "半導體業")}
    _patch_sources(
        monkeypatch,
        universe=universe,
        twse_rows=lambda: [{"stock_id": "2330", "foreign_net": 1000.0, "trust_net": 1000.0}],
        tpex_rows=lambda: [],
    )
    _patch_deep(monkeypatch, verdict="mismatch", tech={})

    result = await night_screener.execute()

    assert result.data_date == ""  # 整批日期不一致 = 數據源異常，不得偽裝成零檔
