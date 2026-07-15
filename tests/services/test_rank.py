from unittest.mock import AsyncMock

import pandas as pd

from services import rank


def _universe():
    return {
        "2330": ("台積電", "半導體業"),
        "2412": ("中華電", "通信網路業"),
        "1101": ("台泥", "水泥工業"),
    }


async def test_rank_join_filters_both_positive_and_sorts_by_amount(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_t86_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [
                            {"stock_id": "2330", "foreign_net": 2_000_000, "trust_net": 500_000},
                            {"stock_id": "2412", "foreign_net": 100_000, "trust_net": -50_000},  # 投信賣超，剔除
                            {"stock_id": "1101", "foreign_net": 300_000, "trust_net": 200_000},
                        ]
                    ),
                )
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 2.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 0.5, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                ]
            )
        ),
    )

    result = await rank._rank_join()

    assert result.data_date == "2026-07-03"
    tickers = [i.ticker for i in result.items]
    assert tickers == ["2330", "1101"]  # 2412 因投信賣超被剔除
    # 2330: (2,000,000+500,000)/1000 張 = 2500 張 * 1000 * 1000.0 = 25億
    assert result.items[0].facts[0] == "外資買超 2,000 張、投信買超 500 張，合計 2,500 張"
    assert "25.00 億元" in result.items[0].facts[1]


async def test_rank_join_empty_when_no_data(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(rank.twse, "fetch_t86_days", AsyncMock(return_value=[]))
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=pd.DataFrame()))

    result = await rank._rank_join()

    assert result.items == []


async def test_rank_join_uses_t86_date_even_when_snapshot_date_differs(monkeypatch):
    # T86 走回溯 (fetch_t86_days) 拿到最近交易日；收盤快照若日期不一致
    # (例如盤後發布時間差)，data_date 應以 T86 為準，金額仍以最近收盤價估算
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_t86_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [{"stock_id": "1101", "foreign_net": 300_000, "trust_net": 200_000}]
                    ),
                )
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-02"},
                ]
            )
        ),
    )

    result = await rank._rank_join()

    assert result.data_date == "2026-07-03"  # 以 T86 日報的交易日為準
    assert [i.ticker for i in result.items] == ["1101"]


async def test_rank_join_handles_duplicate_stock_id_in_day_all(monkeypatch):
    # 若 TWSE 全市場快照對同一檔股票回傳重複列，set_index 後 .get() 會回傳
    # 一個 2 元素 Series 而非純量，導致 pd.isna() 的真值判斷炸掉整條排行指令。
    # 這裡驗證函式改用 drop_duplicates 後不會崩潰，並能算出合理結果。
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_t86_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [{"stock_id": "1101", "foreign_net": 300_000, "trust_net": 200_000}]
                    ),
                )
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 31.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},  # 重複列，收盤價不同
                ]
            )
        ),
    )

    result = await rank._rank_join()  # 不應拋出 ValueError

    tickers = [i.ticker for i in result.items]
    assert tickers == ["1101"]
    assert result.items[0].score > 0  # 挑其中一列算出合理金額，而非崩潰


async def test_rank_ratio_filters_market_cap_and_positive_delta(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_qfiis_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [
                            {"stock_id": "2330", "foreign_ratio": 80.0, "shares_outstanding": 25_900_000_000},  # 大型股，市值超過門檻
                            {"stock_id": "1101", "foreign_ratio": 45.5, "shares_outstanding": 300_000_000},  # 市值 300M*30=90億，< 100億門檻
                        ]
                    ),
                ),
                (
                    "2026-07-02",
                    pd.DataFrame(
                        [
                            {"stock_id": "2330", "foreign_ratio": 79.5, "shares_outstanding": 25_900_000_000},
                            {"stock_id": "1101", "foreign_ratio": 44.0, "shares_outstanding": 300_000_000},
                        ]
                    ),
                ),
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                ]
            )
        ),
    )

    result = await rank._rank_ratio()

    tickers = [i.ticker for i in result.items]
    assert tickers == ["1101"]  # 2330 市值 259 億 > 100 億門檻，剔除
    assert round(result.items[0].score, 2) == 1.5  # 45.5 - 44.0
    assert "45.50%" in result.items[0].facts[0]
    assert "+1.50 個百分點" in result.items[0].facts[0]


async def test_rank_ratio_handles_duplicate_stock_id_in_lookup_frames(monkeypatch):
    # 同上，驗證 prev_ratio 與 close_by_id 兩個 lookup Series 都對重複列免疫。
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_qfiis_days",
        AsyncMock(
            return_value=[
                (
                    "2026-07-03",
                    pd.DataFrame(
                        [
                            {"stock_id": "1101", "foreign_ratio": 45.5, "shares_outstanding": 300_000_000},
                        ]
                    ),
                ),
                (
                    "2026-07-02",
                    pd.DataFrame(
                        [
                            {"stock_id": "1101", "foreign_ratio": 44.0, "shares_outstanding": 300_000_000},
                            {"stock_id": "1101", "foreign_ratio": 43.0, "shares_outstanding": 300_000_000},  # 重複列，比例不同
                        ]
                    ),
                ),
            ]
        ),
    )
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 31.0, "change_pct": 1.0, "volume": 1, "date": "2026-07-03"},  # 重複列，收盤價不同
                ]
            )
        ),
    )

    result = await rank._rank_ratio()  # 不應拋出 ValueError

    tickers = [i.ticker for i in result.items]
    assert tickers == ["1101"]
    assert result.items[0].score > 0  # 挑其中一列算出合理增幅，而非崩潰


async def test_rank_breakout_two_stage_filter(monkeypatch):
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 40_000_000, "date": "2026-07-03"},
                    {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 1.0, "volume": 1_000_000, "date": "2026-07-03"},  # 漲幅未達 3%，第一階段剔除
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 4.0, "volume": 5_000_000, "date": "2026-07-03"},  # 量增倍數不足，第二階段剔除
                ]
            )
        ),
    )

    async def fake_fetch_daily_price(ticker, days=10):
        if ticker == "2330":
            # 前 5 日均量 10,000,000 → 今日 40,000,000 / 10,000,000 = 4 倍
            volumes = [10_000_000] * 5 + [40_000_000]
        else:  # 1101：前 5 日均量 4,000,000 → 5,000,000 / 4,000,000 = 1.25 倍，不足 3 倍
            volumes = [4_000_000] * 5 + [5_000_000]
        # 最後一列日期須與 TWSE 的 data_date ("2026-07-03") 對齊
        return pd.DataFrame(
            {
                "date": ["2026-06-27", "2026-06-28", "2026-06-29", "2026-06-30", "2026-07-02", "2026-07-03"],
                "volume": volumes,
            }
        )

    monkeypatch.setattr(rank.finmind, "fetch_daily_price", fake_fetch_daily_price)

    result = await rank._rank_breakout()

    tickers = [i.ticker for i in result.items]
    assert tickers == ["2330"]
    assert result.items[0].facts[0] == "今日成交量為 5 日均量的 4.0 倍"
    assert result.items[0].facts[1] == "今日漲幅 +5.00%"


async def test_rank_breakout_skips_candidate_when_finmind_lags_twse(monkeypatch):
    # FinMind 若落後 TWSE 一天（收盤後常見的資料時間差），最後一列日期就不等於
    # TWSE 快照的 data_date，此時「前 5 日」視窗會悄悄偏移一天，算出的均量基準
    # 就不是真正對應今日的比較基礎。應直接剔除該候選，而非給出錯誤的倍數訊號。
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 40_000_000, "date": "2026-07-03"},
                ]
            )
        ),
    )

    async def fake_fetch_daily_price(ticker, days=10):
        # 最後一列日期為 2026-07-02，落後 TWSE 的 data_date "2026-07-03" 一天
        return pd.DataFrame(
            {
                "date": ["2026-06-26", "2026-06-27", "2026-06-28", "2026-06-29", "2026-06-30", "2026-07-02"],
                "volume": [10_000_000] * 5 + [40_000_000],
            }
        )

    monkeypatch.setattr(rank.finmind, "fetch_daily_price", fake_fetch_daily_price)

    result = await rank._rank_breakout()

    assert result.items == []


async def test_rank_breakout_one_failing_check_does_not_kill_the_rest(monkeypatch):
    # 單一候選的 FinMind 呼叫拋例外時，只捨棄該檔，其餘候選照常產出
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    monkeypatch.setattr(
        rank.twse,
        "fetch_stock_day_all",
        AsyncMock(
            return_value=pd.DataFrame(
                [
                    {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 40_000_000, "date": "2026-07-03"},
                    {"stock_id": "1101", "name": "台泥", "close": 30.0, "change_pct": 4.0, "volume": 20_000_000, "date": "2026-07-03"},
                ]
            )
        ),
    )

    async def fake_fetch_daily_price(ticker, days=10):
        if ticker == "1101":
            raise RuntimeError("boom")  # 模擬單檔深度檢查炸掉
        return pd.DataFrame(
            {
                "date": ["2026-06-27", "2026-06-28", "2026-06-29", "2026-06-30", "2026-07-02", "2026-07-03"],
                "volume": [10_000_000] * 5 + [40_000_000],
            }
        )

    monkeypatch.setattr(rank.finmind, "fetch_daily_price", fake_fetch_daily_price)

    result = await rank._rank_breakout()

    assert [i.ticker for i in result.items] == ["2330"]


async def test_run_rank_caches_same_day_result(monkeypatch):
    monkeypatch.setattr(rank, "_rank_cache", rank.DailyCache())
    # run_rank 只快取「非空」結果 (與 screener.py 的 if result.candidates 慣例一致)，
    # 這裡用非空 items 才能驗證第二次呼叫確實命中快取。
    fake_result = rank.RankResult(
        "join", "2026-07-03", [rank.RankItem("2330", "台積電", "半導體業", 1.0, ["fact"])]
    )
    mock_runner = AsyncMock(return_value=fake_result)
    monkeypatch.setattr(rank, "_rank_join", mock_runner)

    first = await rank.run_rank("join")
    second = await rank.run_rank("join")

    assert first is fake_result
    assert second is fake_result
    mock_runner.assert_awaited_once()


def test_build_theme_context_includes_industry_and_facts():
    result = rank.RankResult(
        "join",
        "2026-07-03",
        [
            rank.RankItem("2330", "台積電", "半導體業", 100.0, ["外資買超 2,500 張"]),
            rank.RankItem("2454", "聯發科", "半導體業", 90.0, ["外資買超 1,200 張"]),
        ],
    )

    context = rank.build_theme_context(result, "外資+投信同步買超")

    assert "外資+投信同步買超" in context
    assert "2026-07-03" in context
    assert "【2330 台積電】產業別：半導體業；外資買超 2,500 張" in context
    assert "【2454 聯發科】產業別：半導體業；外資買超 1,200 張" in context


async def test_rank_breakout_reports_anomaly_when_candidates_date_mismatch(monkeypatch):
    # 台股 13:30 收盤後 FinMind 先有當日日K、TWSE 快照 15:30 才換版：
    # 這段窗口所有候選都會日期不一致，必須回報數據源異常而非「零檔通過」
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    day_all = pd.DataFrame(
        [
            {"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 1_000_000, "date": "2026-07-09"},
            {"stock_id": "2412", "name": "中華電", "close": 120.0, "change_pct": 4.0, "volume": 1_000_000, "date": "2026-07-09"},
        ]
    )
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=day_all))
    stale_price = pd.DataFrame(
        {
            "date": [f"2026-06-{d:02d}" for d in range(20, 27)],  # 最新 06-26 ≠ 快照 07-09
            "volume": [1_000_000.0] * 7,
        }
    )
    monkeypatch.setattr(rank.finmind, "fetch_daily_price", AsyncMock(return_value=stale_price))

    result = await rank._rank_breakout()

    assert result.items == []
    assert result.data_date == ""  # 空字串 = 異常，run_rank 不快取、cog 顯示數據源異常


async def test_rank_breakout_keeps_date_when_zero_pass_is_genuine(monkeypatch):
    # 日期一致但量比不足 → 真的零檔通過，data_date 必須保留
    monkeypatch.setattr(rank.twse, "get_universe", AsyncMock(return_value=_universe()))
    day_all = pd.DataFrame(
        [{"stock_id": "2330", "name": "台積電", "close": 1000.0, "change_pct": 5.0, "volume": 1_000_000, "date": "2026-07-09"}]
    )
    monkeypatch.setattr(rank.twse, "fetch_stock_day_all", AsyncMock(return_value=day_all))
    fresh_price = pd.DataFrame(
        {
            "date": ["2026-07-02", "2026-07-03", "2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09"],
            "volume": [1_000_000.0] * 6,  # 量比 = 1，不過 3 倍門檻
        }
    )
    monkeypatch.setattr(rank.finmind, "fetch_daily_price", AsyncMock(return_value=fresh_price))

    result = await rank._rank_breakout()

    assert result.items == []
    assert result.data_date == "2026-07-09"
