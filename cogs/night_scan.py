"""模組 H：夜間策略掃描「法人鎖碼·窒息量築底」。

- /夜掃訂閱 /夜掃退訂  頻道級推播訂閱 (比照 /track_add 的頻道綁定模式)
- /夜掃               立即執行 (當日結果快取，重複查詢不重跑)
- run_night_scan()    APScheduler 於週一至週五 21:00 呼叫；
                      以「法人日報基準日 == 今天」判定今日有開盤，休市靜默跳過
"""
from __future__ import annotations

import logging
from datetime import date

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, select

from db.models import NightScanSub
from db.session import SessionFactory
from services import night_screener
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

TITLE = "🌙 夜間策略掃描｜法人鎖碼·窒息量築底"
RULE_TEXT = (
    "投信連 3 買或外資連 2 買 ＋ 月營收 YoY>20% 且 MoM>0 ＋ "
    "MACD 綠柱收斂 ＋ KD 低檔金叉 ＋ 窒息量縮"
)
FOOTER_TEXT = "上市＋上櫃 · 純量化篩選 · 僅供研究參考，非投資建議"


def _funnel_text(result: night_screener.NightScanResult) -> str:
    text = (
        f"法人連買初篩 **{result.streak_passed}** 檔 → "
        f"深度驗證 **{result.deep_checked}** 檔 → "
        f"營收關通過 **{result.revenue_passed}** 檔 → "
        f"全條件通過 **{len(result.candidates)}** 檔"
        f"（數據基準日 {result.data_date}）"
    )
    beyond = result.streak_passed - result.deep_checked
    if beyond > 0:
        text += f"\n⚙️ 另有 {beyond} 檔連買標的未進入深度驗證（FinMind 免費額度上限）"
    if result.skipped_mismatch:
        text += f"\n⚙️ {result.skipped_mismatch} 檔因數據日期不一致跳過"
    return text


def build_scan_embed(result: night_screener.NightScanResult) -> discord.Embed:
    if not result.data_date:
        # 數據源故障 ≠ 零檔通過：包裝成紀律性空手會誤導交易決策
        embed = discord.Embed(
            title=TITLE,
            description=(
                f"（{RULE_TEXT}）\n\n"
                "⚠️ 數據源暫時無法取得，本次掃描未能產出，請稍後再試。"
            ),
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    funnel = _funnel_text(result)
    if not result.candidates:
        embed = discord.Embed(
            title=TITLE,
            description=f"（{RULE_TEXT}）\n\n今日無符合全部條件的標的。\n\n{funnel}",
            color=discord.Color.dark_grey(),
        )
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    embed = discord.Embed(
        title=TITLE,
        description=f"（{RULE_TEXT}）\n\n{funnel}",
        color=discord.Color.purple(),
    )
    for c in result.candidates[:25]:  # Discord Embed field 上限 25
        embed.add_field(
            name=f"{c.ticker} {c.name}（{c.market}·{c.industry}）",
            value="\n".join(c.facts),
            inline=False,
        )
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class NightScanCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # 當日掃描結果快取 (15:30 發布線見 DailyCache；21:00 後跑的結果當日有效)
        self._cache: DailyCache[night_screener.NightScanResult] = DailyCache()

    async def _scan(self) -> night_screener.NightScanResult:
        cached = self._cache.get("night")
        if cached is not None:
            return cached
        result = await night_screener.execute()
        if result.data_date:  # 數據源異常不快取，可立即重試
            self._cache.set("night", result)
        return result

    @app_commands.command(
        name="夜掃訂閱", description="本頻道訂閱夜間策略掃描（開盤日 21:00 自動推播）"
    )
    async def night_subscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            existing = await session.get(NightScanSub, interaction.channel_id)
            if existing is None:
                session.add(
                    NightScanSub(
                        channel_id=interaction.channel_id,
                        guild_id=interaction.guild_id or 0,
                    )
                )
                await session.commit()
        await interaction.response.send_message(
            "✅ 本頻道已訂閱夜間策略掃描，每個開盤日 21:00 自動推播。"
        )

    @app_commands.command(name="夜掃退訂", description="本頻道取消夜間策略掃描推播")
    async def night_unsubscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            result = await session.execute(
                delete(NightScanSub).where(
                    NightScanSub.channel_id == interaction.channel_id
                )
            )
            await session.commit()
        if result.rowcount:
            await interaction.response.send_message("🗑️ 本頻道已退訂夜間策略掃描。", ephemeral=True)
        else:
            await interaction.response.send_message("❌ 本頻道原本就沒有訂閱。", ephemeral=True)

    @app_commands.command(
        name="夜掃", description="立即執行夜間策略掃描（法人鎖碼·窒息量築底）"
    )
    async def night_scan_now(self, interaction: discord.Interaction) -> None:
        # 全市場初篩 + 40 檔深度驗證可能耗時 1-3 分鐘，必須先 defer
        await interaction.response.defer(thinking=True)
        result = await self._scan()
        await interaction.followup.send(embed=build_scan_embed(result))

    async def run_night_scan(self) -> None:
        """排程入口 (週一至週五 21:00)。法人日報基準日 ≠ 今天 = 休市，靜默跳過。"""
        result = await self._scan()
        if result.data_date and result.data_date != date.today().isoformat():
            logger.info("夜掃：今日休市（最新法人日報 %s），跳過推播", result.data_date)
            return
        async with SessionFactory() as session:
            subs = (await session.execute(select(NightScanSub))).scalars().all()
        if not subs:
            logger.info("夜掃：無訂閱頻道，跳過推播")
            return
        embed = build_scan_embed(result)  # 數據源異常 (data_date 空) 也推播，讓訂閱者知道掃描失敗
        for sub in subs:
            try:
                channel = self.bot.get_channel(sub.channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(sub.channel_id)
                await channel.send(embed=embed)
            except Exception:
                logger.exception("夜掃推播至頻道 %s 失敗", sub.channel_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NightScanCog(bot))
