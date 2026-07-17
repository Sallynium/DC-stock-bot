"""Marketaux 財經新聞 API 客戶端 (模組 I 晨間簡報新聞來源)。

同步 REST API（即時回應，非任務制），取代原本的 NewsCatcher CatchAll——
該服務的非同步任務端點在 Zeabur 上持續遭 Cloudflare 擋 403（本機驗證過
同一支程式碼、同一組 header 完全正常，判定是雲端主機 IP 被判定為高風險，
不是 header 內容問題），換用本模組徹底避開該問題；詳見
docs/ARCHITECTURE.md「生產環境踩過的坑」一節。

未設 MARKETAUX_API_KEY 時直接回傳 ""，晨報該區塊顯示降級文字，
不影響其餘三個區塊 (沿用 shioaji_client.py 的「未設金鑰回空值」慣例)。
"""
from __future__ import annotations

import logging
from typing import Any

import aiohttp

import config

logger = logging.getLogger(__name__)

BASE_URL = "https://api.marketaux.com/v1/news/all"


async def _fetch_json(params: dict[str, Any]) -> dict[str, Any] | None:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.error(
                        "Marketaux 查詢失敗: HTTP %d %s", resp.status, body[:500]
                    )
                    return None
                return await resp.json()
    except Exception:
        logger.exception("Marketaux 查詢發生例外")
        return None


def build_news_summary(records: list[dict[str, Any]], limit: int = 5) -> str:
    """結構化紀錄 → 文字摘要區塊 (供 Gemini context 組裝，比照 context_builder.py 慣例)。"""
    lines: list[str] = []
    for record in records[:limit]:
        title = record.get("title") or ""
        if not title:
            continue
        description = record.get("description") or ""
        entities = record.get("entities") or []
        sentiments = [
            e["sentiment_score"] for e in entities if e.get("sentiment_score") is not None
        ]
        line = f"- {title}"
        if description:
            line += f"：{description}"
        if sentiments:
            avg = sum(sentiments) / len(sentiments)
            line += f"（情緒分數：{avg:+.2f}）"
        lines.append(line)
    return "\n".join(lines)


async def fetch_morning_news(symbols: str = "TSM") -> str:
    """查詢指定股票代號相關新聞並摘要文字化。任一步驟失敗回傳 ""。"""
    if not config.MARKETAUX_API_KEY:
        return ""
    params = {
        "api_token": config.MARKETAUX_API_KEY,
        "symbols": symbols,
        "filter_entities": "true",
        "language": "en",
        "limit": 5,
    }
    data = await _fetch_json(params)
    if data is None:
        return ""
    return build_news_summary(data.get("data") or [])
