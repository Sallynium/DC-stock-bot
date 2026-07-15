from types import SimpleNamespace
from unittest.mock import AsyncMock

from cogs import recommend
from services.nl_screener import Candidate, ScreenOutcome, ScreenQuery


def _query(unsupported=()):
    return ScreenQuery(
        filters=(),
        sort_factor="foreign_trust_gap_lots",
        sort_desc=True,
        t86_days=1,
        interpretation="把「最懸殊」解讀為外資與投信買賣超張數差的絕對值",
        unsupported=tuple(unsupported),
    )


def _outcome(deep_note=""):
    return ScreenOutcome(
        data_date="2026-07-10",
        passed=42,
        candidates=[Candidate("2330", "台積電", "半導體業", ["差距：4,000"])],
        deep_note=deep_note,
    )


def test_cog_module_imports_and_command_registered():
    # 中文指令名/參數名在 import 時就會被 discord.py 驗證，能 import 即代表合法
    command = recommend.RecommendCog.recommend
    assert command.name == "推薦"


def test_result_embed_shows_interpretation_and_stats():
    embed = recommend.build_result_embed(_query(), _outcome(), "AI 決選文")
    values = {f.name: f.value for f in embed.fields}
    assert "把「最懸殊」解讀為" in values["🧠 AI 條件解讀"]
    assert "42" in values["📊 量化篩選"]
    assert "2026-07-10" in values["📊 量化篩選"]


def test_result_embed_shows_unsupported_and_deep_note():
    embed = recommend.build_result_embed(
        _query(unsupported=["投顧買賣超：無公開數據，已改用投信"]),
        _outcome(deep_note="⚙️ 深度條件僅驗證初篩前 30 檔"),
        "AI 決選文",
    )
    values = {f.name: f.value for f in embed.fields}
    assert "投顧買賣超" in values["⚠️ 無對應數據的條件"]
    assert "前 30 檔" in values["📊 量化篩選"]


def test_no_match_message_includes_factor_menu():
    message = recommend._no_match_message("排序因子無法對應", ("投顧買賣超",))
    assert "投顧買賣超" in message
    assert "可用的篩選因子" in message
    assert len(message) <= 2000


def _fake_interaction():
    return SimpleNamespace(
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
    )


async def test_recommend_short_circuits_when_all_conditions_unsupported(monkeypatch):
    # 翻譯 schema 強制回傳合法排序因子，「整句超出範圍」會以空 filters + 非空
    # unsupported 通過驗證；此時跑全市場等於無條件掃描，必須短路
    raw = {
        "filters": [],
        "sort": {"factor": "close", "direction": "desc"},
        "interpretation": "此工具無法查詢即時台指期貨價格",
        "unsupported": ["查詢即時台指期貨價格：超出選股條件翻譯器範圍"],
    }
    monkeypatch.setattr(
        recommend.gemini_ai, "translate_screen_query", AsyncMock(return_value=raw)
    )
    execute_mock = AsyncMock()
    monkeypatch.setattr(recommend.nl_screener, "execute", execute_mock)
    pick_mock = AsyncMock()
    monkeypatch.setattr(recommend.gemini_ai, "pick_top", pick_mock)

    interaction = _fake_interaction()
    cog = recommend.RecommendCog(bot=None)
    await recommend.RecommendCog.recommend.callback(cog, interaction, "查即時台指期報價", 5)

    execute_mock.assert_not_awaited()
    pick_mock.assert_not_awaited()
    message = interaction.followup.send.await_args.args[0]
    assert "條件無法對應" in message
    assert "台指期" in message


async def test_recommend_sends_error_text_when_pick_top_fails(monkeypatch):
    raw = {
        "filters": [{"factor": "per", "op": "<", "value": "12"}],
        "sort": {"factor": "dividend_yield", "direction": "desc"},
        "interpretation": "本益比低於 12 倍，依殖利率排序",
        "unsupported": [],
    }
    monkeypatch.setattr(
        recommend.gemini_ai, "translate_screen_query", AsyncMock(return_value=raw)
    )
    monkeypatch.setattr(recommend.nl_screener, "execute", AsyncMock(return_value=_outcome()))
    monkeypatch.setattr(
        recommend.gemini_ai,
        "pick_top",
        AsyncMock(return_value="⚠️ AI 決選引擎暫時無法回應，請稍後再試。"),
    )

    interaction = _fake_interaction()
    cog = recommend.RecommendCog(bot=None)
    await recommend.RecommendCog.recommend.callback(cog, interaction, "便宜又會配息", 5)

    call = interaction.followup.send.await_args
    assert "embed" not in call.kwargs  # 失敗不得包進成功樣式的結果 Embed
    assert call.args[0].startswith("⚠️")
