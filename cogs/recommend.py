"""模組 G：/推薦 自然語言選股。

流程：Gemini 翻譯白話條件 → DSL 驗證 → 全市場向量化篩選 (services/nl_screener)
     → Gemini 決選 N 檔 → Discord Embed (含 AI 條件解讀，讓使用者驗證翻譯對不對)。

NL 條件每次不同，結果不做快取；底層全市場快照皆有 DailyCache，
重複查詢只多花 Gemini 呼叫、不多耗數據源額度。
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import gemini_ai, nl_screener

logger = logging.getLogger(__name__)

TITLE = "🤖 StockMaster AI 自訂條件選股"
FOOTER_TEXT = "Gemini AI · 自然語言選股 · 上市普通股 · 僅供研究參考，非投資建議"


def _no_match_message(reason: str, unsupported: tuple[str, ...]) -> str:
    lines = [f"❌ 條件無法對應可用數據：{reason}", ""]
    if unsupported:
        lines.append("以下條件沒有對應的公開數據：")
        lines.extend(f"- {u}" for u in unsupported)
        lines.append("")
    lines.append(nl_screener.factor_menu())
    return "\n".join(lines)[:2000]  # Discord 訊息長度上限


def build_result_embed(
    query: nl_screener.ScreenQuery,
    outcome: nl_screener.ScreenOutcome,
    analysis: str,
) -> discord.Embed:
    embed = discord.Embed(
        title=TITLE,
        description=analysis[:4000],
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="🧠 AI 條件解讀",
        value=(query.interpretation or "—")[:1000],
        inline=False,
    )
    if query.unsupported:
        embed.add_field(
            name="⚠️ 無對應數據的條件",
            value="\n".join(f"- {u}" for u in query.unsupported)[:1000],
            inline=False,
        )
    stats = (
        f"全市場通過條件 **{outcome.passed}** 檔 → "
        f"進入 AI 決選 **{len(outcome.candidates)}** 檔"
        f"（數據基準日 {outcome.data_date}）"
    )
    if outcome.deep_note:
        stats += f"\n{outcome.deep_note}"
    embed.add_field(name="📊 量化篩選", value=stats, inline=False)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class RecommendCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="推薦",
        description="AI 自然語言選股：用白話描述條件，翻譯成量化因子後全市場篩選",
    )
    @app_commands.describe(
        條件="白話描述選股條件，例：外資買超跟投信差距最懸殊的",
        檔數="AI 決選檔數 (1-10，預設 5)",
    )
    async def recommend(
        self,
        interaction: discord.Interaction,
        條件: str,
        檔數: app_commands.Range[int, 1, 10] = 5,
    ) -> None:
        # 翻譯 + 全市場篩選 + 深度驗證可能耗時數十秒到 2 分鐘，必須先 defer
        await interaction.response.defer(thinking=True)

        raw = await gemini_ai.translate_screen_query(條件.strip())
        if raw is None:
            await interaction.followup.send("⚠️ AI 條件翻譯引擎暫時無法回應，請稍後再試。")
            return

        try:
            query = nl_screener.parse_query(raw)
        except nl_screener.QueryParseError as exc:
            unsupported = tuple(
                str(u) for u in (raw.get("unsupported") or []) if str(u).strip()
            )
            await interaction.followup.send(_no_match_message(str(exc), unsupported))
            return

        if not query.filters and query.unsupported:
            # 整句都翻不成可用因子：空 filters 掃全市場等於無條件掃描，
            # 徒燒數據源與 Gemini Pro 決選額度，直接回覆「條件無法對應」
            await interaction.followup.send(
                _no_match_message("所有條件都沒有對應的公開數據", query.unsupported)
            )
            return

        outcome = await nl_screener.execute(query)
        if not outcome.data_date:
            # 數據源故障必須區分於「真的 0 檔通過」，不可包裝成篩選結果
            await interaction.followup.send(
                "⚠️ 數據源暫時無法取得（證交所/FinMind 連線異常），請稍後再試。"
            )
            return
        if not outcome.candidates:
            await interaction.followup.send(
                f"🧠 AI 條件解讀：{query.interpretation}\n\n"
                f"今日全市場沒有標的通過這組條件（數據基準日 {outcome.data_date}）。\n"
                "可以換個說法或放寬條件再試一次。"
            )
            return

        context = nl_screener.build_context(query, outcome)
        analysis = await gemini_ai.pick_top(context, min(檔數, len(outcome.candidates)))
        if analysis.startswith("⚠️"):
            # 慣例：⚠️ 開頭 = 可重試錯誤 (services/gemini_ai)，不得混進結果 Embed
            await interaction.followup.send(
                f"{analysis}\n（量化篩選已完成，{outcome.passed} 檔通過；"
                "重新執行相同條件即可再次決選。）"
            )
            return
        await interaction.followup.send(embed=build_result_embed(query, outcome, analysis))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RecommendCog(bot))
