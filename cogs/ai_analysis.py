"""模組 C：Gemini AI 股評大師功能群 (交互式認知運算)。

提供三個 Slash Commands (/why /revenue /sentiment) 與
盤後日報 Embed 下方的三顆持久化互動按鈕 (DynamicItem，重啟後仍可響應)。
"""
from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from services import context_builder, gemini_ai

logger = logging.getLogger(__name__)

TICKER_RE = r"(?P<ticker>[0-9A-Za-z\.]{1,10})"

ANALYSIS_META = {
    "why": ("📊 為何漲跌？", discord.Color.blue(), "首席分析師因果解讀"),
    "revenue": ("🧾 營收健檢", discord.Color.gold(), "基本面營收動能診斷"),
    "sentiment": ("🌡️ 市場情緒", discord.Color.purple(), "行為金融舆情量化"),
}


async def run_analysis(interaction: discord.Interaction, kind: str, ticker: str) -> None:
    """共用分析流程：defer → 組 Context → 呼叫 Gemini → 回覆 Embed。"""
    await interaction.response.defer(thinking=True)

    if kind == "why":
        context = await context_builder.build_why_context(ticker)
    elif kind == "revenue":
        context = await context_builder.build_revenue_context(ticker)
    else:
        context = await context_builder.build_sentiment_context(ticker)

    result = await gemini_ai.analyze(kind, context)

    label, color, subtitle = ANALYSIS_META[kind]
    embed = discord.Embed(
        title=f"{label}｜{ticker}",
        description=result[:4000],
        color=color,
    )
    embed.set_footer(text=f"Gemini AI · {subtitle}")
    await interaction.followup.send(embed=embed)


class WhyButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=rf"btn_why_change:{TICKER_RE}",
):
    def __init__(self, ticker: str) -> None:
        super().__init__(
            discord.ui.Button(
                label="📊 為何漲跌？",
                style=discord.ButtonStyle.primary,
                custom_id=f"btn_why_change:{ticker}",
            )
        )
        self.ticker = ticker

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str], /):
        return cls(match["ticker"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await run_analysis(interaction, "why", self.ticker)


class RevenueButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=rf"btn_rev_health:{TICKER_RE}",
):
    def __init__(self, ticker: str) -> None:
        super().__init__(
            discord.ui.Button(
                label="🧾 營收健檢",
                style=discord.ButtonStyle.success,
                custom_id=f"btn_rev_health:{ticker}",
            )
        )
        self.ticker = ticker

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str], /):
        return cls(match["ticker"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await run_analysis(interaction, "revenue", self.ticker)


class SentimentButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=rf"btn_mkt_sentiment:{TICKER_RE}",
):
    def __init__(self, ticker: str) -> None:
        super().__init__(
            discord.ui.Button(
                label="🌡️ 市場情緒",
                style=discord.ButtonStyle.secondary,
                custom_id=f"btn_mkt_sentiment:{ticker}",
            )
        )
        self.ticker = ticker

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str], /):
        return cls(match["ticker"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await run_analysis(interaction, "sentiment", self.ticker)


def build_analysis_view(ticker: str) -> discord.ui.View:
    """盤後日報底部動態交互 UI 區：三大分析按鈕。"""
    view = discord.ui.View(timeout=None)
    view.add_item(WhyButton(ticker))
    view.add_item(RevenueButton(ticker))
    view.add_item(SentimentButton(ticker))
    return view


class AIAnalysisCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="why", description="AI 首席分析師：解讀今日漲跌的因果邏輯鏈")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def why(self, interaction: discord.Interaction, ticker: str) -> None:
        await run_analysis(interaction, "why", ticker.strip())

    @app_commands.command(name="revenue", description="AI 會計師：診斷月營收動能是否見頂衰竭")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def revenue(self, interaction: discord.Interaction, ticker: str) -> None:
        await run_analysis(interaction, "revenue", ticker.strip())

    @app_commands.command(name="sentiment", description="AI 行為金融專家：量化市場多空情緒佔比")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def sentiment(self, interaction: discord.Interaction, ticker: str) -> None:
        await run_analysis(interaction, "sentiment", ticker.strip())


async def setup(bot: commands.Bot) -> None:
    bot.add_dynamic_items(WhyButton, RevenueButton, SentimentButton)
    await bot.add_cog(AIAnalysisCog(bot))
