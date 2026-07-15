from cogs import night_scan
from services.night_screener import NightCandidate, NightScanResult


def _result(**kw):
    base = dict(
        data_date="2026-07-09",
        streak_passed=120,
        deep_checked=40,
        revenue_passed=12,
        skipped_mismatch=0,
        candidates=[],
    )
    base.update(kw)
    return NightScanResult(**base)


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
    assert "今日無符合全部條件的標的" in embed.description
    assert "120" in embed.description and "40" in embed.description and "12" in embed.description
    assert "80 檔連買標的未進入深度驗證" in embed.description  # 120-40


def test_candidates_embed_lists_market_and_facts():
    cand = NightCandidate(
        "3081", "聯亞", "光電業", "上櫃",
        ["收盤 50.00｜量為 5 日均量 0.60 倍（窒息量）", "月營收 YoY +30.0%、MoM +5.0%"],
    )
    embed = night_scan.build_scan_embed(_result(candidates=[cand]))
    assert embed.fields[0].name == "3081 聯亞（上櫃·光電業）"
    assert "窒息量" in embed.fields[0].value
