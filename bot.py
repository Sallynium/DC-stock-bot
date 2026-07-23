"""StockMaster Bot 入口：Discord Gateway 長連線 + APScheduler 定時任務。

排程 (Asia/Taipei)：
  週一至週五 09:00–13:30 每 5 分鐘  → 模組 A 微循環快照掃描
  週一至週五 13:35                  → 觸發標記統一重設
  週一至週五 15:30                  → 模組 B 盤後籌碼日報
  週一至週五 21:00                  → 模組 H 夜間策略掃描
  週一至週五 06:30                  → 模組 I 晨間美股/夜盤簡報
"""
from __future__ import annotations

import asyncio
import logging

import discord
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from discord.ext import commands

import config
from db.session import init_db
from services import finmind, twse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("stockmaster")

COGS = ["cogs.alerts", "cogs.daily_report", "cogs.ai_analysis", "cogs.screener", "cogs.rank", "cogs.quote", "cogs.recommend", "cogs.night_scan", "cogs.morning_brief", "cogs.help_info"]


class StockMasterBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix=config.COMMAND_PREFIX, intents=intents)
        self.scheduler = AsyncIOScheduler(timezone=config.TAIPEI_TZ)

    async def setup_hook(self) -> None:
        await init_db()
        logger.info("資料庫初始化完成 (%s)", config.DATABASE_URL.split("@")[-1])

        for cog in COGS:
            # 逐模組隔離：單一 cog 載入失敗不應拖垮其餘功能與排程註冊
            try:
                await self.load_extension(cog)
                logger.info("已載入模組: %s", cog)
            except Exception:
                logger.exception("模組 %s 載入失敗，已跳過（其餘功能不受影響）", cog)

        self.tree.error(self._on_app_command_error)

        self._register_jobs()
        self.scheduler.start()

        synced = await self.tree.sync()
        logger.info("已同步 %d 個 Slash Commands", len(synced))

    async def _on_app_command_error(
        self, interaction: discord.Interaction, error: Exception
    ) -> None:
        """Slash command 未捕捉例外的最後防線：留 log 並回覆使用者，
        避免互動永遠卡在「思考中」且無任何錯誤訊息。"""
        command = interaction.command.name if interaction.command else "?"
        logger.error("Slash command /%s 執行失敗", command, exc_info=error)
        message = "⚠️ 指令執行時發生未預期錯誤，請稍後再試。"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            pass  # 連錯誤訊息都發不出去 (逾時/權限)，只能靠上面的 log

    def _register_jobs(self) -> None:
        alerts_cog = self.get_cog("AlertsCog")
        report_cog = self.get_cog("DailyReportCog")

        if alerts_cog is not None:
            # 模組 A：盤中微循環 (09:00–13:55 觸發，13:30 後由 cog 內部守衛跳過)
            self.scheduler.add_job(
                alerts_cog.run_market_scan,
                trigger="cron",
                day_of_week="mon-fri",
                hour="9-13",
                minute="*/5",
                id="market_scan",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
            # 盤後統一重設觸發標記
            self.scheduler.add_job(
                alerts_cog.reset_triggers,
                trigger="cron",
                day_of_week="mon-fri",
                hour=13,
                minute=35,
                id="reset_triggers",
                replace_existing=True,
            )
        else:
            logger.error("AlertsCog 未載入，盤中掃描/觸發重設排程未註冊")

        if report_cog is not None:
            # 模組 B：15:30 盤後日報 (證交所全量籌碼清算完成後)
            self.scheduler.add_job(
                report_cog.run_daily_report,
                trigger="cron",
                day_of_week="mon-fri",
                hour=15,
                minute=30,
                id="daily_report",
                replace_existing=True,
            )
        else:
            logger.error("DailyReportCog 未載入，盤後日報排程未註冊")

        night_cog = self.get_cog("NightScanCog")
        if night_cog is not None:
            # 模組 H：開盤日 21:00 夜間策略掃描 (休市判定在 cog 內，以法人日報基準日為準)
            self.scheduler.add_job(
                night_cog.run_night_scan,
                trigger="cron",
                day_of_week="mon-fri",
                hour=21,
                minute=0,
                id="night_scan",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
        else:
            logger.error("NightScanCog 未載入，夜間掃描排程未註冊")

        morning_cog = self.get_cog("MorningBriefCog")
        if morning_cog is not None:
            # 模組 I：開盤日 06:30 晨間美股/夜盤簡報
            self.scheduler.add_job(
                morning_cog.run_morning_brief,
                trigger="cron",
                day_of_week="mon-fri",
                hour=6,
                minute=30,
                id="morning_brief",
                max_instances=1,
                coalesce=True,
                replace_existing=True,
            )
        else:
            logger.error("MorningBriefCog 未載入，晨間簡報排程未註冊")

    async def on_ready(self) -> None:
        logger.info("已登入 Discord: %s (ID: %s)", self.user, self.user.id)
        # 斷線重連後的自我修復：確認排程器仍在運行、任務未遺失
        if not self.scheduler.running:
            logger.warning("偵測到排程器停擺，執行自我修復重啟")
            self.scheduler.start()
        for job_id in ("market_scan", "reset_triggers", "daily_report", "night_scan", "morning_brief"):
            if self.scheduler.get_job(job_id) is None:
                logger.warning("排程任務 %s 遺失，重新註冊", job_id)
                self._register_jobs()
                break
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching, name="台股盤勢 📈"
            )
        )

    async def close(self) -> None:
        """優雅關閉：Discord 連線收尾後，釋放共用 HTTP 連線池。"""
        await super().close()
        await asyncio.gather(twse.close_session(), finmind.close_session())

    async def on_disconnect(self) -> None:
        logger.warning("Discord Gateway 連線中斷，等待自動重連...")

    async def on_resumed(self) -> None:
        logger.info("Discord Gateway 連線已恢復")


def main() -> None:
    if not config.DISCORD_TOKEN:
        raise SystemExit("❌ 未設定 DISCORD_TOKEN 環境變數，無法啟動。")
    bot = StockMasterBot()
    # reconnect=True：Gateway 斷線自動重連 (PRD 第 6 節)
    bot.run(config.DISCORD_TOKEN, reconnect=True)


if __name__ == "__main__":
    main()
