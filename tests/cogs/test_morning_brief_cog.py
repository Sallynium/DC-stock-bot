from datetime import datetime

import config
from cogs import morning_brief as morning_brief_cog
from services.morning_brief import MorningBriefResult
from services.shioaji_client import Snapshot


def _snapshot():
    return Snapshot(
        ticker="TXFR1", close=44831.0, change_pct=-1.88, volume=12858,
        high=45450.0, low=44720.0, buy_price=44831.0, sell_price=44836.0,
        ts=datetime.now(config.TAIPEI_TZ),
    )


def test_commands_registered_with_chinese_names():
    assert morning_brief_cog.MorningBriefCog.morning_subscribe.name == "晨報訂閱"
    assert morning_brief_cog.MorningBriefCog.morning_unsubscribe.name == "晨報退訂"
    assert morning_brief_cog.MorningBriefCog.morning_brief_now.name == "晨報"


def test_embed_shows_all_sections_on_full_success():
    result = MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2), "tsm_adr": (200.0, -3.5)},
        txf=_snapshot(),
        news_text="- 台積電Q2淨利大增77%",
        blurb="美股收紅，台指期夜盤走弱，今日開盤可能震盪。",
    )
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert "道瓊工業指數" in values["📈 美股收盤"]
    assert "44,831" in values["🌙 台指期夜盤"]
    assert "台積電Q2淨利大增77%" in values["📰 相關財經新聞"]
    assert "美股收紅" in values["🤖 今日開盤展望"]


def test_embed_marks_each_failed_section_independently():
    result = MorningBriefResult()  # 全部預設值 = 全部降級
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert values["📈 美股收盤"].startswith("⚠️")
    assert values["🌙 台指期夜盤"].startswith("⚠️")
    assert values["📰 相關財經新聞"].startswith("⚠️")
    assert values["🤖 今日開盤展望"].startswith("⚠️")


def test_embed_partial_failure_only_marks_failed_sections():
    result = MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2)},
        txf=None,
        news_text="- 測試新聞",
        blurb="測試摘要",
    )
    embed = morning_brief_cog.build_brief_embed(result)
    values = {f.name: f.value for f in embed.fields}
    assert not values["📈 美股收盤"].startswith("⚠️")
    assert values["🌙 台指期夜盤"].startswith("⚠️")
    assert not values["📰 相關財經新聞"].startswith("⚠️")


def test_embed_clamps_oversized_field_to_discord_limit():
    # 2026-07-21 生產環境事故：Marketaux 5 則新聞疊起來超過 Discord 單一
    # 欄位 1024 字元上限，導致 channel.send() 整則被拒絕、早上完全沒推播
    result = MorningBriefResult(
        news_text="- " + "測試新聞內容" * 200,  # 遠超過 1024 字元
        blurb="測試摘要" * 100,
    )
    embed = morning_brief_cog.build_brief_embed(result)
    for field in embed.fields:
        assert len(field.value) <= 1024
