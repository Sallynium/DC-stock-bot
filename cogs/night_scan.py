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

TITLE = "🌙 夜間策略掃描｜小資族法人潛伏"
RULE_TEXT = (
    f"流動性≥{night_screener.MIN_TURNOVER / 1e8:.1f}億 ＋ 法人偏多 ＋ "
    f"月營收 YoY>{night_screener.REV_YOY_GATE:.0f}% ＋ 站上月線 ＋ "
    "技術面三選二｜滿分 100 分評分排名"
)
FOOTER_TEXT = "上市＋上櫃 · 純量化篩選 · 僅供研究參考，非投資建議"

# Discord embed 全體上限 6000 字元，每檔約 350 字元；留足描述與頁尾餘裕
DISPLAY_CAP = 10


def _funnel_text(result: night_screener.NightScanResult) -> str:
    text = (
        f"流動性護欄 **{result.liquid_passed}** 檔 → "
        f"法人偏多 **{result.inst_passed}** 檔 → "
        f"深度驗證 **{result.deep_checked}** 檔 → "
        f"營收關通過 **{result.revenue_passed}** 檔 → "
        f"達關注門檻 **{len(result.candidates)}** 檔"
        f"（數據基準日 {result.data_date}）"
    )
    beyond = result.inst_passed - result.deep_checked
    if beyond > 0:
        text += f"\n⚙️ 另有 {beyond} 檔法人偏多標的未進入深度驗證（FinMind 免費額度上限）"
    if result.skipped_mismatch:
        text += f"\n⚙️ {result.skipped_mismatch} 檔因數據日期不一致跳過"
    return text


def _add_candidates(
    embed: discord.Embed, cands: list[night_screener.NightCandidate]
) -> None:
    for c in cands[:DISPLAY_CAP]:
        embed.add_field(
            name=f"{c.score:.0f} 分｜{c.ticker} {c.name}（{c.market}·{c.industry}）",
            value="\n".join(c.facts)[:1024],  # Discord 單一 field 上限
            inline=False,
        )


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
        # 未達門檻不硬湊推薦：照實說沒有，但把最接近的列出來供自行研究，
        # 否則「每天都給 N 檔」會讓分數失去意義、養成每天都該買的習慣
        note = f"今日無達 {night_screener.SCORE_GATE:.0f} 分關注門檻的標的。"
        if result.near_misses:
            note += (
                f"\n以下為當日最高分的 {len(result.near_misses)} 檔"
                f"（最高 {result.near_misses[0].score:.0f} 分，**未達門檻、非推薦**），"
                "僅供了解今天盤面接近的樣貌。"
            )
        embed = discord.Embed(
            title=TITLE,
            description=f"（{RULE_TEXT}）\n\n{note}\n\n{funnel}",
            color=discord.Color.dark_grey(),
        )
        _add_candidates(embed, result.near_misses)
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    strong = sum(1 for c in result.candidates if c.score >= night_screener.SCORE_STRONG)
    head = f"共 **{len(result.candidates)}** 檔達關注門檻"
    if strong:
        head += f"，其中 **{strong}** 檔達 {night_screener.SCORE_STRONG:.0f} 分強烈關注"
    embed = discord.Embed(
        title=TITLE,
        description=f"（{RULE_TEXT}）\n\n{head}\n\n{funnel}",
        color=discord.Color.purple(),
    )
    _add_candidates(embed, result.candidates)
    if len(result.candidates) > DISPLAY_CAP:
        embed.add_field(
            name="⋯",
            value=f"另有 {len(result.candidates) - DISPLAY_CAP} 檔達門檻未列出（版面上限）",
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
