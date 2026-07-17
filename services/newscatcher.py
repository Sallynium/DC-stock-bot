"""NewsCatcher CatchAll 非同步搜尋 API 客戶端 (模組 I 晨間簡報財經新聞來源)。

CatchAll 是任務制 API：送出查詢 (submit) → 輪詢狀態 (status) → 拉結果 (pull)。
單一查詢實測 (2026-07-16) 約 2 分鐘完成，官方文件寫最壞情況 10-15 分鐘。
帳號限制同時只能跑 1 個 job (Jobs_Concurrency=1)，故用模組級 asyncio.Lock()
序列化存取，避免 06:30 排程與使用者手動 /晨報 撞在一起搶任務名額。

未設 NEWSCATCHER_API_KEY 時直接回傳 ""，晨報該區塊顯示降級文字，
不影響其餘三個區塊 (沿用 shioaji_client.py 的「未設金鑰回空值」慣例)。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

import config

logger = logging.getLogger(__name__)

BASE_URL = "https://catchall.newscatcherapi.com"
POLL_INTERVAL_SECONDS = 45.0
POLL_TIMEOUT_SECONDS = 720.0  # 12 分鐘，留安全邊際給 Discord followup 15 分鐘上限

_lock = asyncio.Lock()


def _headers() -> dict[str, str]:
    return {
        "x-api-key": config.NEWSCATCHER_API_KEY,
        # CatchAll 前面掛 Cloudflare，會擋掉表明自己是機器人的 UA (403)；
        # 實測 (2026-07-16/17) 必須用瀏覽器樣式 UA 才能通過。
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    }


async def submit_job(query: str, limit: int = 10) -> str | None:
    """送出 CatchAll 查詢任務，回傳 job_id (失敗回 None)。"""
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.post(
                f"{BASE_URL}/catchAll/submit",
                json={"query": query, "limit": limit},
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.error(
                        "NewsCatcher 送出任務失敗 (query=%r): HTTP %d %s",
                        query, resp.status, body[:500],
                    )
                    return None
                data = await resp.json()
                return data.get("job_id")
    except Exception:
        logger.exception("NewsCatcher 送出任務發生例外 (query=%r)", query)
        return None


async def _get_status(job_id: str) -> dict[str, Any] | None:
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.get(
                f"{BASE_URL}/catchAll/status/{job_id}",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.error(
                        "NewsCatcher 查詢任務狀態失敗 (job_id=%s): HTTP %d %s",
                        job_id, resp.status, body[:500],
                    )
                    return None
                return await resp.json()
    except Exception:
        logger.exception("NewsCatcher 查詢任務狀態發生例外 (job_id=%s)", job_id)
        return None


async def poll_until_done(
    job_id: str,
    *,
    interval: float = POLL_INTERVAL_SECONDS,
    timeout: float = POLL_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """輪詢任務狀態直到 completed/failed 或逾時 (回傳 None)。

    用固定次數迴圈 (timeout // interval) 而非 wall-clock 比對，避免時間
    相依造成測試不穩定。
    """
    max_attempts = max(1, int(timeout / interval))
    for _ in range(max_attempts):
        data = await _get_status(job_id)
        if data is None:
            return None
        status = data.get("status")
        if status == "completed":
            return data
        if status == "failed":
            logger.warning("NewsCatcher 任務失敗 (job_id=%s)", job_id)
            return None
        await asyncio.sleep(interval)
    logger.warning("NewsCatcher 任務逾時 (job_id=%s, timeout=%.0fs)", job_id, timeout)
    return None


async def fetch_results(job_id: str) -> list[dict[str, Any]]:
    """拉取已完成任務的結果紀錄。"""
    try:
        async with aiohttp.ClientSession(headers=_headers()) as session:
            async with session.get(
                f"{BASE_URL}/catchAll/pull/{job_id}",
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.error(
                        "NewsCatcher 拉取結果失敗 (job_id=%s): HTTP %d %s",
                        job_id, resp.status, body[:500],
                    )
                    return []
                data = await resp.json()
                return data.get("all_records") or []
    except Exception:
        logger.exception("NewsCatcher 拉取結果發生例外 (job_id=%s)", job_id)
        return []


def build_news_summary(records: list[dict[str, Any]], limit: int = 5) -> str:
    """結構化紀錄 → 文字摘要區塊 (供 Gemini context 組裝，比照 context_builder.py 慣例)。"""
    lines: list[str] = []
    for record in records[:limit]:
        enrichment = record.get("enrichment") or {}
        headline = enrichment.get("news_headline") or record.get("record_title") or ""
        if not headline:
            continue
        detail = enrichment.get("key_details") or ""
        change = enrichment.get("stock_price_change")
        line = f"- {headline}"
        if detail:
            line += f"：{detail}"
        if change:
            line += f"（股價變動：{change}）"
        lines.append(line)
    return "\n".join(lines)


async def fetch_morning_news(query: str) -> str:
    """完整流程：送出 → 輪詢 → 拉結果 → 摘要文字化。任一步驟失敗回傳 ""。"""
    if not config.NEWSCATCHER_API_KEY:
        return ""
    async with _lock:
        job_id = await submit_job(query)
        if job_id is None:
            return ""
        status_data = await poll_until_done(job_id)
        if status_data is None:
            return ""
        records = await fetch_results(job_id)
        return build_news_summary(records)
