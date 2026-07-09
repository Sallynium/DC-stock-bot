"""模組 F：/quote 即時報價 (Shioaji 交易所級數據，yfinance 備援)。"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from services import finmind, market, shioaji_client

logger = logging.getLogger(__name__)


def _price_color(change_pct: float) -> discord.Color:
    """台股慣例：紅漲綠跌，平盤灰。"""
    if change_pct > 0:
        return discord.Color.red()
    if change_pct < 0:
        return discord.Color.green()
    return discord.Color.light_grey()


def _embed_from_snapshot(ticker: str, name: str, snap: shioaji_client.Snapshot) -> discord.Embed:
    arrow = "▲" if snap.change_pct > 0 else ("▼" if snap.change_pct < 0 else "─")
    embed = discord.Embed(
        title=f"📈 即時報價｜{ticker} {name}",
        description=f"**{snap.close:.2f}**  {arrow} {snap.change_pct:+.2f}%",
        color=_price_color(snap.change_pct),
        timestamp=snap.ts,
    )
    embed.add_field(name="最高 / 最低", value=f"{snap.high:.2f} / {snap.low:.2f}", inline=True)
    embed.add_field(name="成交量", value=f"{snap.volume:,} 張", inline=True)
    if snap.buy_price is not None and snap.sell_price is not None:
        embed.add_field(
            name="買一 / 賣一", value=f"{snap.buy_price:.2f} / {snap.sell_price:.2f}", inline=True
        )
    embed.set_footer(text="數據來源：Shioaji 即時行情")
    return embed


def _embed_from_intraday(ticker: str, name: str, df) -> discord.Embed:
    close = float(df["close"].iloc[-1])
    high = float(df["high"].max()) if "high" in df.columns else close
    low = float(df["low"].min()) if "low" in df.columns else close
    embed = discord.Embed(
        title=f"📈 即時報價｜{ticker} {name}",
        description=f"**{close:.2f}**",
        color=discord.Color.light_grey(),
    )
    embed.add_field(name="今日最高 / 最低", value=f"{high:.2f} / {low:.2f}", inline=True)
    embed.set_footer(text="數據來源：yfinance (延遲報價，Shioaji 暫不可用)")
    return embed


class QuoteCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="quote", description="即時報價：成交價/漲跌/量/買賣一檔")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def quote(self, interaction: discord.Interaction, ticker: str) -> None:
        await interaction.response.defer(thinking=True)
        ticker = ticker.strip()
        name = await finmind.fetch_stock_name(ticker)

        snaps = await shioaji_client.snapshots([ticker])
        snap = snaps.get(ticker)
        if snap is not None and snap.close > 0:
            await interaction.followup.send(embed=_embed_from_snapshot(ticker, name, snap))
            return

        df = await market.fetch_intraday_5m(ticker)
        if df.empty or "close" not in df.columns:
            await interaction.followup.send(f"❌ 查無 **{ticker}** 的行情數據，請確認代號。")
            return
        await interaction.followup.send(embed=_embed_from_intraday(ticker, name, df))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(QuoteCog(bot))
