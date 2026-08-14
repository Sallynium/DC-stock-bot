from cogs import night_scan
from services import night_screener
from services.night_screener import NightCandidate, NightScanResult


def _result(**kw):
    base = dict(
        data_date="2026-07-09",
        liquid_passed=900,
        inst_passed=120,
        deep_checked=40,
        revenue_passed=12,
        skipped_mismatch=0,
        candidates=[],
    )
    base.update(kw)
    return NightScanResult(**base)


def _cand(ticker="3081", name="聯亞", score=72.0):
    return NightCandidate(
        ticker=ticker,
        name=name,
        industry="光電業",
        market="上櫃",
        score=score,
        close=50.0,
        facts=[
            "收盤 50.00｜1 張約 NT$50,000（零股 100 股約 NT$5,000）",
            "月營收 YoY +30.0%、MoM +5.0%",
        ],
    )


def test_commands_registered_with_chinese_names():
    assert night_scan.NightScanCog.night_subscribe.name == "夜掃訂閱"
    assert night_scan.NightScanCog.night_unsubscribe.name == "夜掃退訂"
    assert night_scan.NightScanCog.night_scan_now.name == "夜掃"


def test_anomaly_embed_distinguishes_data_failure():
    embed = night_scan.build_scan_embed(NightScanResult(data_date=""))
    assert "數據源暫時無法取得" in embed.description
    assert "沒有" not in embed.description  # 不得偽裝成「無標的通過」


def test_zero_pass_embed_shows_funnel_and_cap_note():
    embed = night_scan.build_scan_embed(_result())
    assert "無達" in embed.description and "關注門檻" in embed.description
    assert "900" in embed.description and "120" in embed.description
    assert "80 檔法人偏多標的未進入深度驗證" in embed.description  # 120-40


def test_near_misses_are_shown_but_labelled_as_not_recommended():
    embed = night_scan.build_scan_embed(_result(near_misses=[_cand(score=54.0)]))
    assert "未達門檻、非推薦" in embed.description
    assert embed.fields[0].name.startswith("54 分")


def test_candidates_embed_leads_with_score_and_lot_cost():
    embed = night_scan.build_scan_embed(_result(candidates=[_cand()]))
    assert embed.fields[0].name == "72 分｜3081 聯亞（上櫃·光電業）"
    assert "零股" in embed.fields[0].value
    assert "強烈關注" in embed.description  # 72 ≥ SCORE_STRONG


def test_candidate_list_is_capped_with_overflow_note():
    cands = [_cand(ticker=str(1000 + i), score=65.0) for i in range(night_scan.DISPLAY_CAP + 3)]
    embed = night_scan.build_scan_embed(_result(candidates=cands))
    assert len(embed.fields) == night_scan.DISPLAY_CAP + 1  # +1 = 溢出提示
    assert "另有 3 檔達門檻未列出" in embed.fields[-1].value


def test_tier_label_switches_at_strong_threshold():
    assert "強烈關注" in _cand(score=night_screener.SCORE_STRONG).tier
    assert "值得觀察" in _cand(score=night_screener.SCORE_STRONG - 1).tier
