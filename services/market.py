"""即時/盤中行情服務 — 雙源 facade。

Shioaji 交易所級即時報價優先；失敗或未設金鑰時無縫 fallback yfinance。
既有函式簽名不變，cogs 無感切換。
yfinance 為同步庫，一律以 asyncio.to_thread 包裝避免阻塞事件循環。
台股代號自動補 .TW 後綴 (上櫃 .TWO 由呼叫端指定完整代號亦可)。
"""
from __future__ import annotations

import asyncio
import logging

import pandas as pd
import yfinance as yf

from services import shioaji_client

logger = logging.getLogger(__name__)


def _yahoo_symbol(ticker: str) -> str:
    if ticker.upper().endswith((".TW", ".TWO")):
        return ticker.upper()
    return f"{ticker}.TW"


# ── yfinance 備援層 ─────────────────────────────────────────────


async def _yf_intraday_5m(ticker: str) -> pd.DataFrame:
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


async def _yf_latest_price(ticker: str) -> float | None:
    df = await _yf_intraday_5m(ticker)
    if df.empty or "close" not in df.columns:
        return None
    return float(df["close"].iloc[-1])


# ── 對外介面 (Shioaji 優先 → yfinance 備援) ─────────────────────


async def fetch_latest_prices(tickers: list[str]) -> dict[str, float]:
    """批量最新成交價：一次 Shioaji snapshot 呼叫，缺漏者逐檔 fallback yfinance。"""
    prices: dict[str, float] = {}
    snaps = await shioaji_client.snapshots(tickers)
    for ticker, snap in snaps.items():
        if snap.close > 0:
            prices[ticker] = snap.close
    missing = [t for t in tickers if t not in prices]
    if missing:
        logger.info("Shioaji 缺 %d 檔報價，fallback yfinance: %s", len(missing), missing)
        # _yf_latest_price 內部已吞例外回 None，可安心並發
        results = await asyncio.gather(*(_yf_latest_price(t) for t in missing))
        for ticker, price in zip(missing, results):
            if price is not None:
                prices[ticker] = price
    return prices


async def fetch_latest_price(ticker: str) -> float | None:
    """當前最新成交價 (單檔；批量場景請用 fetch_latest_prices)。"""
    return (await fetch_latest_prices([ticker])).get(ticker)


async def fetch_intraday_5m(ticker: str) -> pd.DataFrame:
    """今日 5 分 K：Shioaji 1 分 K 重採樣優先，失敗 fallback yfinance。"""
    df = await shioaji_client.kbars_5m(ticker)
    if not df.empty and "close" in df.columns:
        return df
    return await _yf_intraday_5m(ticker)


async def fetch_daily_history(ticker: str, period: str = "3mo") -> pd.DataFrame:
    """日 K 歷史 (供盤中 KD 判定)。Shioaji kbars 只有近期數據，維持 yfinance。"""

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
