"""模組 A：盤中即時觸價與技術面監控引擎。

- /alert_price      建立漲破/跌破目標價監控規則
- /alert_indicator  建立 KD 黃金交叉 / 跌破均線監控規則
- /alert_list       查看本人有效規則
- /alert_remove     刪除規則
- run_market_scan() 由 APScheduler 於週一至週五 09:00-13:30 每 5 分鐘呼叫
- reset_triggers()  盤後 13:30 統一重設 is_triggered
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

import discord
import pandas as pd
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, select, update

import config
from db.models import AlertRule, UserConfig
from db.session import SessionFactory
from services import indicators, market

logger = logging.getLogger(__name__)

CONDITION_LABELS = {
    "PRICE_GT": "漲破目標價",
    "PRICE_LT": "跌破目標價",
    "KD_GOLDEN_CROSS": "KD 黃金交叉",
    "BREAK_DOWN_MA": "跌破均線",
}

# 逐檔掃描的併發閘門：KD 規則每檔要抓盤中 + 日 K 兩份數據，
# 串行掃描在監控股一多時會吃掉整個 5 分鐘排程窗口
SCAN_CONCURRENCY = 5


async def ensure_user(session, guild_id: int, user_id: int) -> None:
    """確保 users_config 中存在 (guild, user) 關聯。"""
    existing = await session.get(UserConfig, (guild_id, user_id))
    if existing is None:
        session.add(UserConfig(guild_id=guild_id, user_id=user_id))


class AlertsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ---------- Slash Commands ----------

    @app_commands.command(name="alert_price", description="建立盤中觸價監控：漲破或跌破目標價時 @ 通知你")
    @app_commands.describe(ticker="股票代號，例如 2330", direction="觸發方向", target="目標價格")
    @app_commands.choices(
        direction=[
            app_commands.Choice(name="漲破", value="PRICE_GT"),
            app_commands.Choice(name="跌破", value="PRICE_LT"),
        ]
    )
    async def alert_price(
        self,
        interaction: discord.Interaction,
        ticker: str,
        direction: app_commands.Choice[str],
        target: float,
    ) -> None:
        ticker = ticker.strip()
        async with SessionFactory() as session:
            await ensure_user(session, interaction.guild_id, interaction.user.id)
            rule = AlertRule(
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
                channel_id=interaction.channel_id,
                ticker=ticker,
                condition_type=direction.value,
                target_value=target,
            )
            session.add(rule)
            await session.commit()

        await interaction.response.send_message(
            f"✅ 已建立監控：**{ticker}** {direction.name} **{target}**。"
            f"觸發時將於本頻道 @ 通知你。",
            ephemeral=True,
        )

    @app_commands.command(name="alert_indicator", description="建立盤中技術指標監控：KD 黃金交叉或跌破均線")
    @app_commands.describe(
        ticker="股票代號，例如 2330",
        indicator="指標類型",
        param="參數：跌破均線時指定 MA 長度 (例如 20 = 月線)；KD 交叉可留空",
    )
    @app_commands.choices(
        indicator=[
            app_commands.Choice(name="KD交叉", value="KD_GOLDEN_CROSS"),
            app_commands.Choice(name="跌破均線", value="BREAK_DOWN_MA"),
        ]
    )
    async def alert_indicator(
        self,
        interaction: discord.Interaction,
        ticker: str,
        indicator: app_commands.Choice[str],
        param: int | None = None,
    ) -> None:
        ticker = ticker.strip()
        if indicator.value == "BREAK_DOWN_MA" and (param is None or param <= 0):
            await interaction.response.send_message(
                "❌ 訂閱「跌破均線」時必須提供正整數參數，例如 20 代表月線 MA20。",
                ephemeral=True,
            )
            return

        async with SessionFactory() as session:
            await ensure_user(session, interaction.guild_id, interaction.user.id)
            rule = AlertRule(
                user_id=interaction.user.id,
                guild_id=interaction.guild_id,
                channel_id=interaction.channel_id,
                ticker=ticker,
                condition_type=indicator.value,
                ma_period=param if indicator.value == "BREAK_DOWN_MA" else None,
            )
            session.add(rule)
            await session.commit()

        detail = f" (MA{param})" if indicator.value == "BREAK_DOWN_MA" else ""
        await interaction.response.send_message(
            f"✅ 已建立監控：**{ticker}** {indicator.name}{detail}。",
            ephemeral=True,
        )

    @app_commands.command(name="alert_list", description="查看你目前的所有監控規則")
    async def alert_list(self, interaction: discord.Interaction) -> None:
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(AlertRule).where(
                        AlertRule.user_id == interaction.user.id,
                        AlertRule.guild_id == interaction.guild_id,
                    )
                )
            ).scalars().all()

        if not rows:
            await interaction.response.send_message("目前沒有任何監控規則。", ephemeral=True)
            return

        lines = []
        for r in rows:
            label = CONDITION_LABELS.get(r.condition_type, r.condition_type)
            extra = ""
            if r.target_value is not None:
                extra = f" @ {float(r.target_value):.2f}"
            if r.ma_period:
                extra = f" (MA{r.ma_period})"
            state = "🔔 已觸發" if r.is_triggered else "👁️ 監控中"
            lines.append(f"`{str(r.alert_id)[:8]}` **{r.ticker}** {label}{extra} — {state}")

        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="alert_remove", description="刪除一條監控規則 (輸入 /alert_list 顯示的 8 碼 ID)")
    @app_commands.describe(alert_id="規則 ID 前 8 碼")
    async def alert_remove(self, interaction: discord.Interaction, alert_id: str) -> None:
        async with SessionFactory() as session:
            rows = (
                await session.execute(
                    select(AlertRule).where(AlertRule.user_id == interaction.user.id)
                )
            ).scalars().all()
            target = next(
                (r for r in rows if str(r.alert_id).startswith(alert_id.strip().lower())),
                None,
            )
            if target is None:
                await interaction.response.send_message("❌ 找不到該規則 ID。", ephemeral=True)
                return
            await session.execute(
                delete(AlertRule).where(AlertRule.alert_id == target.alert_id)
            )
            await session.commit()

        await interaction.response.send_message(
            f"🗑️ 已刪除 **{target.ticker}** 的監控規則。", ephemeral=True
        )

    # ---------- 排程核心：微循環快照掃描 ----------

    async def run_market_scan(self) -> None:
        """每 5 分鐘微循環：檢查所有未觸發規則。"""
        now = datetime.now(config.TAIPEI_TZ)
        # 13:30 後的整點殘餘排程直接跳過
        if now.hour == config.MARKET_CLOSE_HOUR and now.minute > config.MARKET_CLOSE_MINUTE:
            return

        async with SessionFactory() as session:
            rules = (
                await session.execute(
                    select(AlertRule).where(AlertRule.is_triggered.is_(False))
                )
            ).scalars().all()

        if not rules:
            return

        by_ticker: dict[str, list[AlertRule]] = {}
        for rule in rules:
            by_ticker.setdefault(rule.ticker, []).append(rule)

        # 一次批量抓全部監控股的即時價 (Shioaji snapshot 一個 API 呼叫)
        prices = await market.fetch_latest_prices(list(by_ticker))

        sem = asyncio.Semaphore(SCAN_CONCURRENCY)

        async def scan_one(ticker: str, ticker_rules: list[AlertRule]) -> None:
            async with sem:
                try:
                    await self._scan_ticker(ticker, ticker_rules, prices.get(ticker))
                except Exception:
                    # 單檔失敗只捨棄該檔，不拖垮整輪掃描 (與批量檢查慣例一致)
                    logger.exception("掃描 %s 時發生未捕獲異常", ticker)

        await asyncio.gather(*(scan_one(t, r) for t, r in by_ticker.items()))

    async def _scan_ticker(
        self, ticker: str, rules: list[AlertRule], snapshot_price: float | None
    ) -> None:
        needs_intraday = any(
            r.condition_type in ("BREAK_DOWN_MA", "KD_GOLDEN_CROSS") for r in rules
        )
        intraday = pd.DataFrame()
        if needs_intraday or snapshot_price is None:
            intraday = await market.fetch_intraday_5m(ticker)

        latest_price = snapshot_price
        if latest_price is None:
            if intraday.empty or "close" not in intraday.columns:
                logger.warning("無法取得 %s 盤中數據，本輪跳過", ticker)
                return
            latest_price = float(intraday["close"].iloc[-1])

        needs_kd = any(r.condition_type == "KD_GOLDEN_CROSS" for r in rules)
        daily: pd.DataFrame | None = None
        if needs_kd:
            daily = await market.fetch_daily_history(ticker)

        for rule in rules:
            triggered, detail = self._evaluate(rule, latest_price, intraday, daily)
            if triggered:
                await self._notify(rule, ticker, latest_price, detail)

    def _evaluate(
        self,
        rule: AlertRule,
        latest_price: float,
        intraday: pd.DataFrame,
        daily: pd.DataFrame | None,
    ) -> tuple[bool, str]:
        ctype = rule.condition_type
        if ctype == "PRICE_GT" and rule.target_value is not None:
            if latest_price > float(rule.target_value):
                return True, f"最新價 {latest_price:.2f} 已漲破目標價 {float(rule.target_value):.2f}"
        elif ctype == "PRICE_LT" and rule.target_value is not None:
            if latest_price < float(rule.target_value):
                return True, f"最新價 {latest_price:.2f} 已跌破目標價 {float(rule.target_value):.2f}"
        elif ctype == "BREAK_DOWN_MA" and rule.ma_period:
            if intraday.empty or "close" not in intraday.columns:
                return False, ""
            if indicators.is_break_down_ma(intraday["close"], latest_price, rule.ma_period):
                return True, f"最新價 {latest_price:.2f} 實時跌破 MA{rule.ma_period}"
        elif ctype == "KD_GOLDEN_CROSS" and daily is not None and not daily.empty:
            if intraday.empty or "high" not in intraday.columns:
                return False, ""
            # 以日 K 歷史為基期，將最後一根替換為含今日最新價的即時數據
            df = daily.copy()
            today_high = float(intraday["high"].max())
            today_low = float(intraday["low"].min())
            df.iloc[-1, df.columns.get_loc("close")] = latest_price
            df.iloc[-1, df.columns.get_loc("high")] = max(
                float(df["high"].iloc[-1]), today_high
            )
            df.iloc[-1, df.columns.get_loc("low")] = min(
                float(df["low"].iloc[-1]), today_low
            )
            if indicators.is_kd_golden_cross(df):
                k, d = indicators.latest_kd(df)
                return True, f"KD 黃金交叉成立 (K {k:.1f} 上穿 D {d:.1f})"
        return False, ""

    async def _notify(self, rule: AlertRule, ticker: str, price: float, detail: str) -> None:
        """推送精美 Embed 至設定頻道，強制 <@user_id> 標記訂閱者。"""
        channel = self.bot.get_channel(rule.channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(rule.channel_id)
            except discord.HTTPException:
                logger.warning("找不到通知頻道 %s，規則 %s 略過", rule.channel_id, rule.alert_id)
                return

        label = CONDITION_LABELS.get(rule.condition_type, rule.condition_type)
        embed = discord.Embed(
            title=f"🚨 觸價警報｜{ticker}",
            description=detail,
            color=discord.Color.red(),
            timestamp=datetime.now(config.TAIPEI_TZ),
        )
        embed.add_field(name="條件類型", value=label, inline=True)
        embed.add_field(name="當前價格", value=f"{price:.2f}", inline=True)
        embed.set_footer(text="StockMaster Bot · 盤中監控引擎")

        await channel.send(content=f"<@{rule.user_id}>", embed=embed)

        async with SessionFactory() as session:
            await session.execute(
                update(AlertRule)
                .where(AlertRule.alert_id == rule.alert_id)
                .values(is_triggered=True)
            )
            await session.commit()
        logger.info("警報觸發: %s %s (%s)", ticker, label, rule.alert_id)

    async def reset_triggers(self) -> None:
        """盤後 13:30 統一將 is_triggered 重設為 False。"""
        async with SessionFactory() as session:
            await session.execute(update(AlertRule).values(is_triggered=False))
            await session.commit()
        logger.info("盤後重設所有觸發標記完成")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AlertsCog(bot))
