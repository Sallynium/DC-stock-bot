"""模組 I：晨間美股/夜盤簡報執行引擎。

spec: docs/superpowers/specs/2026-07-16-morning-brief-design.md
彙整美股三大指數、台積電 ADR (yfinance)、台股夜盤台指期 (Shioaji)、
財經新聞摘要 (NewsCatcher)，交給 Gemini 摘要對今日台股開盤的影響。

四個區塊各自獨立降級：任一數據源失敗只在該區塊標記為不可用，
不拖垮整份簡報 (沿用「數據源故障 ≠ 沒有標的通過」的誠實原則)。
三個數據源彼此獨立，用 asyncio.gather 併行擷取——新聞任務耗時最久
(可達 12 分鐘)，不應讓美股/期貨等秒級查詢陪著它依序等待。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from services import gemini_ai, newscatcher, shioaji_client, us_market

logger = logging.getLogger(__name__)

NEWS_QUERY = "台積電 ADR 或 美股大盤 或 半導體類股 今日重大財經新聞"

US_LABELS = {
    "dow": "道瓊工業指數",
    "sp500": "S&P 500",
    "nasdaq": "那斯達克",
    "tsm_adr": "台積電 ADR",
}


@dataclass
class MorningBriefResult:
    us_indices: dict[str, tuple[float, float]] = field(default_factory=dict)
    txf: shioaji_client.Snapshot | None = None
    news_text: str = ""
    blurb: str = ""


def _build_context(result: MorningBriefResult) -> str:
    lines: list[str] = []

    if result.us_indices:
        lines.append("【美股收盤】")
        for key, label in US_LABELS.items():
            if key in result.us_indices:
                close, change_pct = result.us_indices[key]
                lines.append(f"- {label}：{close:,.2f}（{change_pct:+.2f}%）")
    else:
        lines.append("【美股收盤】暫無法取得")

    if result.txf is not None:
        lines.append(
            f"【台指期夜盤】收盤 {result.txf.close:,.0f}（{result.txf.change_pct:+.2f}%）"
        )
    else:
        lines.append("【台指期夜盤】暫無法取得")

    if result.news_text:
        lines.append("【相關財經新聞】")
        lines.append(result.news_text)
    else:
        lines.append("【相關財經新聞】暫無法取得")

    return "\n".join(lines)


async def execute() -> MorningBriefResult:
    """彙整四個區塊；任一區塊失敗只影響該區塊，不中斷其餘流程。"""
    result = MorningBriefResult()
    us_indices, txf, news_text = await asyncio.gather(
        us_market.fetch_us_snapshot(),
        shioaji_client.fetch_futures_snapshot(),
        newscatcher.fetch_morning_news(NEWS_QUERY),
    )
    result.us_indices = us_indices
    result.txf = txf
    result.news_text = news_text
    context = _build_context(result)
    result.blurb = await gemini_ai.morning_brief(context)
    return result
