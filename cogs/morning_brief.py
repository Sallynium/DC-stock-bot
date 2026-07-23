"""模組 I：晨間美股/夜盤簡報「今日台股開盤前情報」。

- /晨報訂閱 /晨報退訂  頻道級推播訂閱 (比照 /夜掃訂閱 的頻道綁定模式)
- /晨報               立即執行 (當日結果快取，重複查詢不重跑；
                      不論部分區塊是否降級皆快取，避免同日重複觸發
                      三個外部數據源)
- run_morning_brief() APScheduler 於週一至週五 06:30 呼叫
"""
from __future__ import annotations

import logging
from datetime import time

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, select

from db.models import MorningBriefSub
from db.session import SessionFactory
from services import morning_brief
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

TITLE = "🌅 晨間簡報｜美股收盤 · 台股夜盤 · 開盤前情報"
FOOTER_TEXT = "yfinance · Shioaji · Marketaux · 僅供研究參考，非投資建議"
_UNAVAILABLE = "⚠️ 該項數據暫時無法取得"
_DISCORD_DESCRIPTION_LIMIT = 4096  # Embed description 上限；比 field 的 1024 寬裕很多


def _clamp(text: str, limit: int = _DISCORD_DESCRIPTION_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def build_brief_embed(result: morning_brief.MorningBriefResult) -> discord.Embed:
    """四個區塊組成單一 description 段落 (Markdown 粗體當標題)。

    原本用 embed.add_field 分四欄，但單一欄位上限只有 1024 字元，
    Marketaux 多則新聞疊起來很容易超過，一超過整則 channel.send() 就會被
    Discord 拒絕 (2026-07-21 生產環境事故)。description 上限 4096，
    足夠寬裕，改用它組段落實務上不會再被裁切。
    """
    if result.us_indices:
        us_text = "\n".join(
            f"{label}：{result.us_indices[key][0]:,.2f}（{result.us_indices[key][1]:+.2f}%）"
            for key, label in morning_brief.US_LABELS.items()
            if key in result.us_indices
        )
    else:
        us_text = _UNAVAILABLE

    if result.txf is not None:
        txf_text = f"收盤 {result.txf.close:,.0f}（{result.txf.change_pct:+.2f}%）"
    else:
        txf_text = _UNAVAILABLE

    news_text = result.news_text if result.news_text else _UNAVAILABLE
    blurb_text = result.blurb if result.blurb else _UNAVAILABLE

    description = (
        f"**📈 美股收盤**\n{us_text}\n\n"
        f"**🌙 台指期夜盤**\n{txf_text}\n\n"
        f"**📰 相關財經新聞**\n{news_text}\n\n"
        f"**🤖 今日開盤展望**\n{blurb_text}"
    )

    embed = discord.Embed(
        title=TITLE, description=_clamp(description), color=discord.Color.blurple()
    )
    embed.set_footer(text=FOOTER_TEXT)
    return embed


class MorningBriefCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # boundary=time(0,0)：只在跨日時失效 (06:30 產出的簡報應維持到隔天，
        # 而非被 15:30 發布線誤判失效)。不論部分區塊是否降級皆快取——
        # NewsCatcher 帳號同時只能跑 1 個 job，快取太嚴格會導致同一天內
        # 反覆搶任務名額。
        self._cache: DailyCache[morning_brief.MorningBriefResult] = DailyCache(
            boundary=time(0, 0)
        )

    async def _brief(self) -> morning_brief.MorningBriefResult:
        cached = self._cache.get("morning")
        if cached is not None:
            return cached
        result = await morning_brief.execute()
        self._cache.set("morning", result)
        return result

    @app_commands.command(
        name="晨報訂閱", description="本頻道訂閱晨間美股/夜盤簡報（開盤日 06:30 自動推播）"
    )
    async def morning_subscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            existing = await session.get(MorningBriefSub, interaction.channel_id)
            if existing is None:
                session.add(
                    MorningBriefSub(
                        channel_id=interaction.channel_id,
                        guild_id=interaction.guild_id or 0,
                    )
                )
                await session.commit()
        await interaction.response.send_message(
            "✅ 本頻道已訂閱晨間簡報，每個開盤日 06:30 自動推播。"
        )

    @app_commands.command(name="晨報退訂", description="本頻道取消晨間簡報推播")
    async def morning_unsubscribe(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            result = await session.execute(
                delete(MorningBriefSub).where(
                    MorningBriefSub.channel_id == interaction.channel_id
                )
            )
            await session.commit()
        if result.rowcount:
            await interaction.response.send_message("🗑️ 本頻道已退訂晨間簡報。", ephemeral=True)
        else:
            await interaction.response.send_message("❌ 本頻道原本就沒有訂閱。", ephemeral=True)

    @app_commands.command(name="晨報", description="立即產生晨間美股/夜盤簡報")
    async def morning_brief_now(self, interaction: discord.Interaction) -> None:
        # 首次未快取時，NewsCatcher 查詢可能耗時數分鐘，必須先 defer
        await interaction.response.defer(thinking=True)
        result = await self._brief()
        await interaction.followup.send(embed=build_brief_embed(result))

    async def run_morning_brief(self) -> None:
        """排程入口 (週一至週五 06:30)。"""
        result = await self._brief()
        async with SessionFactory() as session:
            subs = (await session.execute(select(MorningBriefSub))).scalars().all()
        if not subs:
            logger.info("晨報：無訂閱頻道，跳過推播")
            return
        embed = build_brief_embed(result)
        for sub in subs:
            try:
                channel = self.bot.get_channel(sub.channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(sub.channel_id)
                await channel.send(embed=embed)
            except Exception:
                logger.exception("晨報推播至頻道 %s 失敗", sub.channel_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MorningBriefCog(bot))
