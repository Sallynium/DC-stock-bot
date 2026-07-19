"""模組 B：每日盤後精美高密度籌碼日報 (Cron Job 15:30 Asia/Taipei)。

- /track_add     將個股加入本頻道的盤後日報追蹤清單
- /track_remove  移除追蹤
- /track_list    查看清單
- /report_now    立即手動產生一份日報 (測試/補發用)
- run_daily_report() 由 APScheduler 於交易日 15:30 呼叫
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select, update

import config
from cogs.ai_analysis import build_analysis_view
from cogs.alerts import ensure_user
from db.models import TrackedTicker
from db.session import SessionFactory
from services import finmind, indicators

logger = logging.getLogger(__name__)


class DailyReportCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ---------- 追蹤清單管理 ----------

    @app_commands.command(name="track_add", description="將個股加入本頻道的盤後日報追蹤清單")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def track_add(self, interaction: discord.Interaction, ticker: str) -> None:
        ticker = ticker.strip()
        async with SessionFactory() as session:
            await ensure_user(session, interaction.guild_id, interaction.user.id)
            existing = (
                await session.execute(
                    select(TrackedTicker).where(
                        TrackedTicker.guild_id == interaction.guild_id,
                        TrackedTicker.channel_id == interaction.channel_id,
                        TrackedTicker.ticker == ticker,
                    )
                )
            ).scalar_one_or_none()
            if existing:
                if not existing.is_active:
                    await session.execute(
                        update(TrackedTicker)
                        .where(TrackedTicker.id == existing.id)
                        .values(is_active=True)
                    )
                    await session.commit()
                    await interaction.response.send_message(
                        f"✅ 已重新啟用 **{ticker}** 的日報追蹤。", ephemeral=True
                    )
                else:
                    await interaction.response.send_message(
                        f"ℹ️ **{ticker}** 已在本頻道的追蹤清單中。", ephemeral=True
                    )
                return
            session.add(
                TrackedTicker(
                    guild_id=interaction.guild_id,
                    user_id=interaction.user.id,
                    channel_id=interaction.channel_id,
                    ticker=ticker,
                    is_active=True,
                )
            )
            await session.commit()

        name = await finmind.fetch_stock_name(ticker)
        await interaction.response.send_message(
            f"✅ 已將 **{ticker} {name}** 加入追蹤清單，每個交易日 15:30 於本頻道推送盤後日報。",
        )

    @app_commands.command(name="track_remove", description="從本頻道日報追蹤清單移除個股")
    @app_commands.describe(ticker="股票代號")
    async def track_remove(self, interaction: discord.Interaction, ticker: str) -> None:
        ticker = ticker.strip()
        async with SessionFactory() as session:
            result = await session.execute(
                update(TrackedTicker)
                .where(
                    TrackedTicker.guild_id == interaction.guild_id,
                    TrackedTicker.channel_id == interaction.channel_id,
                    TrackedTicker.ticker == ticker,
                )
                .values(is_active=False)
            )
            await session.commit()
        if result.rowcount:
            await interaction.response.send_message(f"🗑️ 已停止追蹤 **{ticker}**。", ephemeral=True)
        else:
            await interaction.response.send_message(f"❌ 本頻道未追蹤 **{ticker}**。", ephemeral=True)

    @app_commands.command(name="track_list", description="查看本頻道的日報追蹤清單")
    async def track_list(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(TrackedTicker).where(
                        TrackedTicker.guild_id == interaction.guild_id,
                        TrackedTicker.channel_id == interaction.channel_id,
                        TrackedTicker.is_active.is_(True),
                    )
                )
            ).scalars().all()
        if not rows:
            await interaction.response.send_message("本頻道尚無追蹤個股。", ephemeral=True)
            return
        tickers = "、".join(f"**{r.ticker}**" for r in rows)
        await interaction.response.send_message(f"📋 本頻道追蹤中：{tickers}", ephemeral=True)

    @app_commands.command(name="report_now", description="立即產生指定個股的盤後日報 (測試/補發)")
    @app_commands.describe(ticker="股票代號，例如 2330")
    async def report_now(self, interaction: discord.Interaction, ticker: str) -> None:
        await interaction.response.defer(thinking=True)
        embed, view = await self.build_report(ticker.strip())
        if embed is None:
            await interaction.followup.send(f"❌ 無法取得 **{ticker}** 的盤後數據。")
            return
        await interaction.followup.send(embed=embed, view=view)

    # ---------- 排程核心：15:30 全量日報 ----------

    async def run_daily_report(self) -> None:
        """讀取所有激活追蹤，同股只建一次報告 (省 FinMind 額度)，逐頻道推送。"""
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(TrackedTicker).where(TrackedTicker.is_active.is_(True))
                )
            ).scalars().all()

        # ticker → 頻道集合：同股被多頻道追蹤時共用同一份報告數據
        by_ticker: dict[str, set[int]] = {}
        for r in rows:
            by_ticker.setdefault(r.ticker, set()).add(r.channel_id)
        total = sum(len(chs) for chs in by_ticker.values())
        logger.info("盤後日報開始：%d 檔標的、共 %d 份", len(by_ticker), total)

        for ticker, channel_ids in by_ticker.items():
            try:
                embed, _ = await self.build_report(ticker)
            except Exception:
                logger.exception("產生 %s 日報失敗", ticker)
                continue
            if embed is None:
                logger.warning("跳過 %s：無數據", ticker)
                continue
            for channel_id in channel_ids:
                try:
                    channel = self.bot.get_channel(channel_id)
                    if channel is None:
                        channel = await self.bot.fetch_channel(channel_id)
                    # view 每則訊息各建一份 (無狀態 DynamicItem，建構零成本)
                    await channel.send(embed=embed, view=build_analysis_view(ticker))
                    await asyncio.sleep(1)  # 避免 Discord rate limit
                except Exception:
                    logger.exception("推送 %s 日報至頻道 %s 失敗", ticker, channel_id)

    async def build_report(self, ticker: str):
        """並行請求四大關鍵數據包 → 指標清洗合併 → 產出 Embed + 按鈕 View。"""
        name_task = finmind.fetch_stock_name(ticker)
        daily_task = finmind.fetch_daily_price(ticker, days=120)  # 需 ≥60 交易日算 MA60
        inst_task = finmind.fetch_institutional(ticker)
        share_task = finmind.fetch_shareholding(ticker)
        name, daily, inst, share = await asyncio.gather(
            name_task, daily_task, inst_task, share_task
        )

        if daily.empty or len(daily) < 2:
            return None, None

        daily = daily.sort_values("date").reset_index(drop=True)
        today = daily.iloc[-1]
        prev = daily.iloc[-2]
        close = float(today["close"])
        prev_close = float(prev["close"])
        change_pct = (close - prev_close) / prev_close * 100
        volume = int(today.get("volume", 0))

        # 技術指標清洗合併
        k, d = indicators.latest_kd(daily)
        kd_state = "黃金交叉 ✨" if indicators.is_kd_golden_cross(daily) else (
            "K > D 多方" if k > d else "K < D 空方"
        )
        ma_state = indicators.ma_alignment_label(daily["close"])

        # 籌碼面
        flows = finmind.summarize_institutional(inst)
        holding = finmind.summarize_shareholding(share)

        color_icon = "🟥" if change_pct > 0 else ("🟩" if change_pct < 0 else "⬜")
        embed_color = discord.Color.red() if change_pct > 0 else discord.Color.green()

        today_str = datetime.now(config.TAIPEI_TZ).strftime("%Y/%m/%d")
        embed = discord.Embed(
            title=f"[{ticker} {name}] 盤後多維籌碼日報 - {today_str}",
            color=embed_color,
        )
        embed.add_field(
            name="📐 技術指標面",
            value=(
                f"收盤價：**{close:.2f}**\n"
                f"漲跌幅：{color_icon} **{change_pct:+.2f}%**\n"
                f"成交量：{volume:,} 股\n"
                f"均線排列：{ma_state}\n"
                f"KD：K **{k:.1f}** / D **{d:.1f}** ({kd_state})"
            ),
            inline=True,
        )
        embed.add_field(
            name="💰 核心籌碼面",
            value=(
                f"外資買賣超：**{flows['foreign']:+,}** 張\n"
                f"投信買賣超：**{flows['trust']:+,}** 張\n"
                f"自營商買賣超：**{flows['dealer']:+,}** 張\n"
                f"**外資持股比率：{holding['foreign_ratio']:.2f}%**\n"
                f"**三大法人總持股比例：{holding['total_ratio']:.2f}%**"
            ),
            inline=True,
        )
        embed.set_footer(text="StockMaster Bot · 數據源: FinMind · 點擊下方按鈕啟動 AI 分析")

        return embed, build_analysis_view(ticker)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(DailyReportCog(bot))
