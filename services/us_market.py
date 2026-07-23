"""美股行情服務：晨間簡報 (模組 I) 用的美股三大指數 + 台積電 ADR 快照。

yfinance 為同步庫，一律以 asyncio.to_thread 包裝避免阻塞事件循環，
沿用 services/market.py 的既有慣例。單一標的失敗只跳過該檔，
不影響其餘標的 (呼叫端 services/morning_brief.py 再依整體 dict 是否為空
判斷整個「美股收盤」區塊是否要顯示降級文字)。
"""
from __future__ import annotations

import asyncio
import logging

import yfinance as yf

logger = logging.getLogger(__name__)

TICKERS = {
    "dow": "^DJI",
    "sp500": "^GSPC",
    "nasdaq": "^IXIC",
    "tsm_adr": "TSM",
}


def _fetch_one(symbol: str) -> tuple[float, float] | None:
    df = yf.Ticker(symbol).history(period="5d", interval="1d")
    if df.empty or len(df) < 2 or "Close" not in df.columns:
        return None
    closes = df["Close"]
    latest = float(closes.iloc[-1])
    prev = float(closes.iloc[-2])
    if prev <= 0:
        return None
    return latest, (latest / prev - 1) * 100


async def fetch_us_snapshot() -> dict[str, tuple[float, float]]:
    """回傳 {name: (close, change_pct)}；缺漏的標的不在字典中。"""
    result: dict[str, tuple[float, float]] = {}
    for name, symbol in TICKERS.items():
        try:
            pair = await asyncio.to_thread(_fetch_one, symbol)
        except Exception:
            logger.exception("yfinance 美股快照失敗: %s (%s)", name, symbol)
            continue
        if pair is not None:
            result[name] = pair
    return result
