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
