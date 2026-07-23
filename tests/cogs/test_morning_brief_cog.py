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
    description = embed.description
    assert "**📈 美股收盤**" in description
    assert "道瓊工業指數" in description
    assert "**🌙 台指期夜盤**" in description
    assert "44,831" in description
    assert "**📰 相關財經新聞**" in description
    assert "台積電Q2淨利大增77%" in description
    assert "**🤖 今日開盤展望**" in description
    assert "美股收紅" in description


def test_embed_marks_each_failed_section_independently():
    result = MorningBriefResult()  # 全部預設值 = 全部降級
    embed = morning_brief_cog.build_brief_embed(result)
    assert embed.description.count("⚠️ 該項數據暫時無法取得") == 4


def test_embed_partial_failure_only_marks_failed_sections():
    result = MorningBriefResult(
        us_indices={"dow": (44000.0, 1.2)},
        txf=None,
        news_text="- 測試新聞",
        blurb="測試摘要",
    )
    embed = morning_brief_cog.build_brief_embed(result)
    assert embed.description.count("⚠️ 該項數據暫時無法取得") == 1


def test_embed_clamps_oversized_description_to_discord_limit():
    # 2026-07-21 生產環境事故：Marketaux 5 則新聞疊起來超過 Discord 單一
    # Embed 欄位 1024 字元上限，導致 channel.send() 整則被拒絕、早上完全
    # 沒推播；改用 description（上限 4096）組段落後改用這個上限防呆
    result = MorningBriefResult(
        news_text="- " + "測試新聞內容" * 900,  # 遠超過 4096 字元
        blurb="測試摘要" * 100,
    )
    embed = morning_brief_cog.build_brief_embed(result)
    assert len(embed.description) <= 4096
