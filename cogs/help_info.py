"""/help 全功能總覽。

靜態內容集中在 SECTIONS 一處：新增模組/指令時同步維護本表
(有測試檢查各模組區塊存在，漏更新會紅)。
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    ("📟 即時報價", [
        ("/quote 代號", "交易所級報價：成交價/漲跌/量/買賣一檔"),
    ]),
    ("🚨 盤中監控（頻道綁定）", [
        ("/alert_price", "觸價通知：漲破或跌破目標價"),
        ("/alert_indicator", "KD 黃金交叉、跌破均線通知"),
        ("/alert_list", "查看我的監控規則"),
        ("/alert_remove", "刪除監控規則（8 碼 ID）"),
    ]),
    ("📮 盤後日報（頻道綁定）", [
        ("/track_add 代號", "本頻道訂閱該股日報（開盤日 15:30 推播）"),
        ("/track_remove 代號", "取消訂閱"),
        ("/track_list", "查看本頻道追蹤清單"),
        ("/report_now 代號", "立即產生一份日報"),
    ]),
    ("🤖 AI 股評", [
        ("/why 代號", "首席分析師：解讀今日漲跌因果"),
        ("/revenue 代號", "會計師：月營收動能診斷"),
        ("/sentiment 代號", "行為金融專家：多空情緒佔比"),
    ]),
    ("🎯 智能選股", [
        ("/filter 策略", "三種固定策略全市場初篩 + Gemini 決選 3 檔"),
        ("/推薦 條件 檔數", "白話描述條件，AI 翻譯成量化因子後全市場篩選"),
    ]),
    ("📊 籌碼排行", [
        ("/rank_join", "外資+投信同步買超 Top 10"),
        ("/rank_ratio", "外資持股比日增幅 Top 10（中小型股）"),
        ("/rank_breakout", "帶量突破 Top 10"),
    ]),
    ("🌙 夜間策略掃描（頻道綁定）", [
        ("/夜掃訂閱", "本頻道訂閱（開盤日 21:00 自動推播）"),
        ("/夜掃退訂", "取消訂閱"),
        ("/夜掃", "立即掃描：法人鎖碼·窒息量築底（上市＋上櫃）"),
    ]),
    ("🌅 晨間美股/夜盤簡報（頻道綁定）", [
        ("/晨報訂閱", "本頻道訂閱（開盤日 06:30 自動推播）"),
        ("/晨報退訂", "取消訂閱"),
        ("/晨報", "立即產生：美股收盤＋台指期夜盤＋台積電ADR＋財經新聞"),
    ]),
]


def build_help_embed() -> discord.Embed:
    embed = discord.Embed(
        title="📖 StockMaster 功能總覽",
        description=(
            "標注「頻道綁定」的功能：**在哪個頻道輸入指令，通知/推播就發到那個頻道**，"
            "不需要輸入頻道 ID。"
        ),
        color=discord.Color.blurple(),
    )
    for title, cmds in SECTIONS:
        embed.add_field(
            name=title,
            value="\n".join(f"`{cmd}`｜{desc}" for cmd, desc in cmds),
            inline=False,
        )
    embed.set_footer(text="所有 AI 產出僅供研究參考，非投資建議")
    return embed


class HelpCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="help", description="機器人全功能總覽")
    async def help_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=build_help_embed(), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(HelpCog(bot))
