"""即時/盤中行情服務 (yfinance 5 分鐘級別高頻快照)。

yfinance 為同步庫，一律以 asyncio.to_thread 包裝避免阻塞事件循環。
台股代號自動補 .TW 後綴 (上櫃 .TWO 由呼叫端指定完整代號亦可)。
"""
from __future__ import annotations

import asyncio
import logging

import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)


def _yahoo_symbol(ticker: str) -> str:
    if ticker.upper().endswith((".TW", ".TWO")):
        return ticker.upper()
    return f"{ticker}.TW"


async def fetch_intraday_5m(ticker: str) -> pd.DataFrame:
    """今日 5 分鐘 K 線序列 (欄位標準化為小寫 open/high/low/close/volume)。"""

    def _fetch() -> pd.DataFrame:
        df = yf.Ticker(_yahoo_symbol(ticker)).history(period="1d", interval="5m")
        if df.empty:
            return df
        df.columns = [str(c).lower() for c in df.columns]
        return df

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("yfinance 盤中快照失敗: %s", ticker)
        return pd.DataFrame()


async def fetch_latest_price(ticker: str) -> float | None:
    """當前最新成交價 (取 5 分 K 最後一根收盤)。"""
    df = await fetch_intraday_5m(ticker)
    if df.empty or "close" not in df.columns:
        return None
    return float(df["close"].iloc[-1])


async def fetch_daily_history(ticker: str, period: str = "3mo") -> pd.DataFrame:
    """日 K 歷史 (供盤中 KD 判定：9 日高低點 + 遞迴 K/D 基期)。"""

    def _fetch() -> pd.DataFrame:
        df = yf.Ticker(_yahoo_symbol(ticker)).history(period=period, interval="1d")
        if df.empty:
            return df
        df.columns = [str(c).lower() for c in df.columns]
        return df

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.exception("yfinance 日 K 歷史失敗: %s", ticker)
        return pd.DataFrame()
