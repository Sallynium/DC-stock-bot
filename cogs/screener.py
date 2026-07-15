"""模組 E：AI 智能選股三強 (/filter)。

流程：量化多因子全市場初篩 (services/screener) → 前 15 檔候選
     打包 Context → Gemini 基金經理人決選 3 檔 → Discord Embed 日報。

免費版 FinMind 額度保護：初篩結果與 AI 決選結果皆做當日快取，
同一天重複下 /filter 直接回快取，不重掃全市場、不重呼叫 Gemini。
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import gemini_ai, screener
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

STRATEGY_META = {
    "value": (
        "💎 基本面面俱到（價值型）",
        "本益比 < 15 + 推算 ROE > 15% + 近四季 EPS 連續為正",
        discord.Color.teal(),
    ),
    "momentum": (
        "🚀 三大法人轎子上（籌碼動能型）",
        "外資 + 投信連 5 日同步買超 + 股價站上均線且 MA5 > MA20 > MA60",
        discord.Color.red(),
    ),
    "dividend": (
        "🏦 高殖利率安全牌（存股型）",
        "現金殖利率 > 5% + 連續 5 年配發現金股利 + 最新營收 YoY 為正",
        discord.Color.gold(),
    ),
}

FOOTER_TEXT = "Gemini AI · 量化多因子選股 · 僅供研究參考，非投資建議"


class ScreenerCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # 當日 AI 決選結果快取 (15:30 盤後發布線見 DailyCache)
        self._ai_cache: DailyCache[discord.Embed] = DailyCache()

    @app_commands.command(
        name="filter",
        description="AI 智能選股：量化多因子全市場初篩 + Gemini 三強決選",
    )
    @app_commands.describe(strategy="選股策略類型")
    @app_commands.choices(
        strategy=[
            app_commands.Choice(name="價值投資", value="value"),
            app_commands.Choice(name="籌碼動能", value="momentum"),
            app_commands.Choice(name="高殖利率存股", value="dividend"),
        ]
    )
    async def filter_stocks(
        self, interaction: discord.Interaction, strategy: app_commands.Choice[str]
    ) -> None:
        # 全市場掃描 + 個股驗證可能耗時 1~3 分鐘，必須先 defer
        await interaction.response.defer(thinking=True)
        key = strategy.value
        label, rule, color = STRATEGY_META[key]

        cached = self._ai_cache.get(key)
        if cached is not None:
            await interaction.followup.send(embed=cached)
            return

        result = await screener.run_screen(key)

        if not result.candidates:
            # data_date 為空 = 數據源取得失敗；有日期 = 真的沒有標的通過。
            # 兩者必須區分：把數據故障包裝成「紀律性空手」會誤導交易決策。
            if not result.data_date:
                description = (
                    f"🎯 篩選策略：{label}\n（{rule}）\n\n"
                    "⚠️ 數據源暫時無法取得（證交所/FinMind 連線異常），"
                    "本次篩選未能執行，請稍後再試。"
                )
            else:
                description = (
                    f"🎯 篩選策略：{label}\n（{rule}）\n\n"
                    f"今日全市場沒有任何標的通過量化硬指標（數據基準日 {result.data_date}）。\n"
                    "不硬選、不降標 — 空手觀望也是紀律的一部分。"
                )
            embed = discord.Embed(
                title="🤖 StockMaster AI 智選三強日報",
                description=description,
                color=discord.Color.dark_grey(),
            )
            embed.set_footer(text=FOOTER_TEXT)
            await interaction.followup.send(embed=embed)
            return

        context = screener.build_filter_context(result, label, rule)
        analysis = await gemini_ai.pick_three(context)

        if analysis.startswith("⚠️"):
            # 慣例：⚠️ 開頭 = 可重試錯誤 (services/gemini_ai)，不得混進結果 Embed
            await interaction.followup.send(
                f"{analysis}\n（量化篩選已完成，{len(result.candidates)} 檔進入決選；"
                "重新執行 /filter 即可再次決選。）"
            )
            return

        embed = discord.Embed(
            title="🤖 StockMaster AI 智選三強日報",
            description=analysis[:4000],
            color=color,
        )
        embed.add_field(name="🎯 篩選策略", value=f"{label}\n{rule}", inline=False)
        embed.add_field(
            name="📊 量化初篩",
            value=(
                f"全市場通過硬指標 **{result.passed_first_stage}** 檔 → "
                f"進入 AI 決選 **{len(result.candidates)}** 檔"
                f"（數據基準日 {result.data_date}）"
            ),
            inline=False,
        )
        embed.set_footer(text=FOOTER_TEXT)

        # Gemini 失敗訊息 (⚠️ 開頭) 不快取，讓使用者可立即重試
        if not analysis.startswith("⚠️"):
            self._ai_cache.set(key, embed)
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ScreenerCog(bot))
