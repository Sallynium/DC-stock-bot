"""模組 F：券商級籌碼深度排行 (/rank_join /rank_ratio /rank_breakout)。

流程：全市場籌碼排行 (services/rank) → 前 10 檔 Embed →
     附上「🤖 Gemini 資金流向解析」按鈕，點擊後打包 Context 交給 Gemini
     找出十檔個股的共同產業族群性。
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import gemini_ai, rank

logger = logging.getLogger(__name__)

RANK_META = {
    "join": (
        "🐂 外資+投信同步買超 Top 10",
        "外資與投信今日同步買超，依合計買超金額排序（金額以今日收盤價估算）",
        discord.Color.red(),
    ),
    "ratio": (
        "🔒 外資持股比例增幅 Top 10",
        "市值 < 100 億中小型股，依外資持股比例較前一交易日增幅排序"
        "（TWSE 僅公開外資持股比例，非三大法人合計）",
        discord.Color.blue(),
    ),
    "breakout": (
        "🚀 帶量突破 Top 10",
        "今日漲幅 > 3% 且成交量 > 5 日均量 3 倍，依量增倍數排序",
        discord.Color.orange(),
    ),
}

FOOTER_TEXT = "TWSE 官方數據 · 量化籌碼排行 · 僅供研究參考，非投資建議"


def _build_embed(rank_type: str, result: rank.RankResult) -> discord.Embed:
    label, rule, color = RANK_META[rank_type]
    if not result.items:
        # data_date 為空 = 數據源取得失敗；有日期 = 真的沒有標的通過篩選。
        # 兩者必須區分，數據故障不能被誤讀成「今天市場沒有訊號」。
        if not result.data_date:
            description = (
                f"（{rule}）\n\n⚠️ 數據源暫時無法取得，本次排行未能產出，請稍後再試。"
            )
        else:
            description = (
                f"（{rule}）\n\n今日全市場沒有任何標的通過篩選條件"
                f"（數據基準日 {result.data_date}）。"
            )
        embed = discord.Embed(
            title=label,
            description=description,
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    embed = discord.Embed(title=label, description=f"（{rule}）", color=color)
    for idx, item in enumerate(result.items, 1):
        embed.add_field(
            name=f"{idx}. {item.ticker} {item.name}（{item.industry}）",
            value="\n".join(item.facts),
            inline=False,
        )
    embed.set_footer(text=f"{FOOTER_TEXT}｜數據基準日 {result.data_date}")
    return embed


class RankThemeView(discord.ui.View):
    """排行榜下方的「Gemini 資金流向解析」按鈕；一般 View 而非跨重啟持久化
    的 DynamicItem — 排行資料本身是當日快照，沒有跨重啟互動需求。
    """

    def __init__(self, rank_label: str, context: str) -> None:
        super().__init__(timeout=600)
        self.rank_label = rank_label
        self.context = context
        self._analysis: str | None = None  # 首次成功解析後記憶化，連點不重複燒 API

    @discord.ui.button(label="🤖 Gemini 資金流向解析", style=discord.ButtonStyle.success)
    async def analyze(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.defer(thinking=True)
        # context 是當日快照的凍結內容，答案不會變 —— 同一顆按鈕的重複點擊
        # (或頻道內多人點擊) 共用第一次的成功結果；失敗 (⚠️) 不記憶化可重試
        if self._analysis is not None:
            analysis = self._analysis
        else:
            analysis = await gemini_ai.analyze_theme(self.context)
            if not analysis.startswith("⚠️"):
                self._analysis = analysis
        if analysis.startswith("⚠️"):
            # 慣例：⚠️ 開頭 = 可重試錯誤 (services/gemini_ai)，不得混進結果 Embed
            await interaction.followup.send(f"{analysis}\n（可重新點擊按鈕再試一次。）")
            return
        embed = discord.Embed(
            title=f"🤖 資金流向解析｜{self.rank_label}",
            description=analysis[:4000],
            color=discord.Color.gold(),
        )
        embed.set_footer(text="Gemini AI · 產業族群性解析 · 僅供研究參考")
        await interaction.followup.send(embed=embed)


class RankCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _run(self, interaction: discord.Interaction, rank_type: str) -> None:
        await interaction.response.defer(thinking=True)
        result = await rank.run_rank(rank_type)
        embed = _build_embed(rank_type, result)
        if not result.items:
            await interaction.followup.send(embed=embed)
            return
        label = RANK_META[rank_type][0]
        context = rank.build_theme_context(result, label)
        view = RankThemeView(label, context)
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="rank_join", description="外資+投信今日同步買超排行 Top 10")
    async def rank_join(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "join")

    @app_commands.command(name="rank_ratio", description="外資持股比例日增幅排行 Top 10（中小型股）")
    async def rank_ratio(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "ratio")

    @app_commands.command(name="rank_breakout", description="帶量突破排行 Top 10（量增 3 倍 + 漲幅 3%）")
    async def rank_breakout(self, interaction: discord.Interaction) -> None:
        await self._run(interaction, "breakout")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RankCog(bot))
