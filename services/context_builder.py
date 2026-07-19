"""模組 C 後端上下文數據抓取 (Context Vector) 構建器。

依 PRD 規格表為三種分析各自組裝結構化 Context：
  why       → 漲跌幅 + 三大法人買賣超 + 最新 5 則新聞標題與摘要
  revenue   → 連續 6 個月營收 + MoM + YoY 數據表
  sentiment → 24 小時內舆情/媒體標題文本
"""
from __future__ import annotations

import asyncio

import pandas as pd

from services import finmind


async def build_why_context(ticker: str) -> str:
    # 四包數據互相獨立，並發抓取 (與 daily_report.build_report 同慣例)
    name, daily, inst, news = await asyncio.gather(
        finmind.fetch_stock_name(ticker),
        finmind.fetch_daily_price(ticker, days=10),
        finmind.fetch_institutional(ticker, days=5),
        finmind.fetch_news(ticker, days=2),
    )

    lines = [f"分析標的：{ticker} {name}"]

    if not daily.empty and len(daily) >= 2:
        today = daily.iloc[-1]
        prev = daily.iloc[-2]
        change_pct = (float(today["close"]) - float(prev["close"])) / float(prev["close"]) * 100
        lines.append(
            f"今日收盤 {float(today['close']):.2f}，漲跌幅 {change_pct:+.2f}%，"
            f"成交量 {int(today.get('volume', 0)):,} 股"
        )

    flows = finmind.summarize_institutional(inst)
    lines.append(
        f"今日三大法人買賣超：外資 {flows['foreign']:+,} 張、"
        f"投信 {flows['trust']:+,} 張、自營商 {flows['dealer']:+,} 張"
    )

    news_lines = _format_news(news, limit=5)
    if news_lines:
        lines.append("最新相關財經新聞：")
        lines.extend(news_lines)
    # 若無新聞，交由 gemini_ai 的空值安全閥處理籌碼/量價純數理指令補充
    else:
        lines.append("（當前無重大外部新聞事件，請純粹基於量價特徵與籌碼集中度進行數理解析。）")

    return "\n".join(lines)


async def build_revenue_context(ticker: str) -> str:
    # 多抓 20 個月：近 6 個月每一筆都能對照去年同月計算 YoY
    name, rev = await asyncio.gather(
        finmind.fetch_stock_name(ticker),
        finmind.fetch_month_revenue(ticker, months=20),
    )
    if rev.empty:
        return ""

    rev = rev.sort_values(["revenue_year", "revenue_month"]).reset_index(drop=True)
    lines = [f"分析標的：{ticker} {name}", "近 6 個月營收數據表（單位：元）："]
    recent = rev.tail(6)
    for idx, row in recent.iterrows():
        value = float(row["revenue"])
        mom = "N/A"
        if idx > 0:
            prev_value = float(rev["revenue"].iloc[idx - 1])
            mom = f"{(value / prev_value - 1) * 100:+.2f}%"
        yoy = "N/A"
        same_month_last_year = rev[
            (rev["revenue_year"] == row["revenue_year"] - 1)
            & (rev["revenue_month"] == row["revenue_month"])
        ]
        if not same_month_last_year.empty:
            last = float(same_month_last_year["revenue"].iloc[0])
            yoy = f"{(value / last - 1) * 100:+.2f}%"
        lines.append(
            f"{int(row['revenue_year'])}/{int(row['revenue_month']):02d}："
            f"營收 {value:,.0f}，MoM {mom}，YoY {yoy}"
        )
    return "\n".join(lines)


async def build_sentiment_context(ticker: str) -> str:
    name, news = await asyncio.gather(
        finmind.fetch_stock_name(ticker),
        finmind.fetch_news(ticker, days=1),
    )
    news_lines = _format_news(news, limit=15)
    if not news_lines:
        return ""  # 交由空值安全閥
    return "\n".join(
        [f"分析標的：{ticker} {name}", "24 小時內市場舆情與媒體標題："] + news_lines
    )


def _format_news(news: pd.DataFrame, limit: int) -> list[str]:
    if news.empty or "title" not in news.columns:
        return []
    recent = news.sort_values("date").tail(limit)
    lines = []
    for _, row in recent.iterrows():
        title = str(row.get("title", "")).strip()
        if title:
            lines.append(f"- {title}")
    return lines
