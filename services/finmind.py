"""FinMind API 異步客戶端 (籌碼面與歷史數據主渠道)。

依 PRD 第 6 節：遭遇 HTTP 429 時執行指數型退避重試 (Exponential Backoff)，
嚴禁對證交所網頁 Raw Scraping。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Any

import aiohttp
import pandas as pd

import config

logger = logging.getLogger(__name__)

BASE_URL = "https://api.finmindtrade.com/api/v4/data"
MAX_RETRIES = 5
BASE_BACKOFF_SECONDS = 2.0


async def _request(dataset: str, data_id: str, start_date: str, end_date: str | None = None) -> pd.DataFrame:
    """帶指數退避的 FinMind 請求，回傳 DataFrame (失敗時為空表)。"""
    params: dict[str, Any] = {
        "dataset": dataset,
        "data_id": data_id,
        "start_date": start_date,
    }
    if end_date:
        params["end_date"] = end_date
    if config.FINMIND_API_KEY:
        params["token"] = config.FINMIND_API_KEY

    for attempt in range(MAX_RETRIES):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 429:
                        sleep_for = BASE_BACKOFF_SECONDS * (2**attempt)
                        logger.warning(
                            "FinMind 429 rate limited (%s)，退避 %.1fs 後重試",
                            dataset, sleep_for,
                        )
                        await asyncio.sleep(sleep_for)
                        continue
                    resp.raise_for_status()
                    payload = await resp.json()
                    return pd.DataFrame(payload.get("data", []))
        except aiohttp.ClientError as exc:
            sleep_for = BASE_BACKOFF_SECONDS * (2**attempt)
            logger.warning("FinMind 請求異常 (%s): %s，%.1fs 後重試", dataset, exc, sleep_for)
            await asyncio.sleep(sleep_for)
    logger.error("FinMind %s (%s) 重試 %d 次後仍失敗", dataset, data_id, MAX_RETRIES)
    return pd.DataFrame()


async def fetch_daily_price(ticker: str, days: int = 90) -> pd.DataFrame:
    """過去 N 日歷史日 K 序列 (含 open/high/low/close/成交量)。"""
    start = (date.today() - timedelta(days=days)).isoformat()
    df = await _request("TaiwanStockPrice", ticker, start)
    if df.empty:
        return df
    return df.rename(
        columns={"max": "high", "min": "low", "Trading_Volume": "volume"}
    )


async def fetch_institutional(ticker: str, days: int = 5) -> pd.DataFrame:
    """三大法人買賣超 (外資/投信/自營商)。"""
    start = (date.today() - timedelta(days=days)).isoformat()
    return await _request("TaiwanStockInstitutionalInvestorsBuySell", ticker, start)


async def fetch_shareholding(ticker: str, days: int = 10) -> pd.DataFrame:
    """外資持股比例結構。"""
    start = (date.today() - timedelta(days=days)).isoformat()
    return await _request("TaiwanStockShareholding", ticker, start)


async def fetch_month_revenue(ticker: str, months: int = 8) -> pd.DataFrame:
    """每月營收數據 (供 /revenue 診斷用，多抓 2 個月以計算增率)。"""
    start = (date.today() - timedelta(days=months * 31)).isoformat()
    return await _request("TaiwanStockMonthRevenue", ticker, start)


async def fetch_news(ticker: str, days: int = 2) -> pd.DataFrame:
    """個股相關財經新聞 (標題 + 摘要)。"""
    start = (date.today() - timedelta(days=days)).isoformat()
    return await _request("TaiwanStockNews", ticker, start)


_name_cache: dict[str, str] = {}


async def fetch_stock_name(ticker: str) -> str:
    """查詢個股中文名稱 (帶記憶體快取)。"""
    if ticker in _name_cache:
        return _name_cache[ticker]
    df = await _request("TaiwanStockInfo", ticker, "2020-01-01")
    name = ticker
    if not df.empty and "stock_name" in df.columns:
        name = str(df["stock_name"].iloc[0])
    _name_cache[ticker] = name
    return name


def summarize_institutional(df: pd.DataFrame) -> dict[str, int]:
    """整理最新一個交易日的三大法人買賣超 (單位: 張)。

    FinMind buy/sell 單位為股，除以 1000 轉為張。
    """
    result = {"foreign": 0, "trust": 0, "dealer": 0}
    if df.empty or "date" not in df.columns:
        return result
    latest_date = df["date"].max()
    day = df[df["date"] == latest_date]
    mapping = {
        "Foreign_Investor": "foreign",
        "Investment_Trust": "trust",
        "Dealer_self": "dealer",
        "Dealer_Hedging": "dealer",
    }
    for _, row in day.iterrows():
        key = mapping.get(str(row.get("name", "")))
        if key:
            net_shares = int(row.get("buy", 0)) - int(row.get("sell", 0))
            result[key] += net_shares // 1000
    return result


def summarize_shareholding(df: pd.DataFrame) -> dict[str, float]:
    """取最新的外資持股比率與三大法人(全體外資+陸資等)總持股比例。"""
    result = {"foreign_ratio": 0.0, "total_ratio": 0.0}
    if df.empty:
        return result
    latest = df.sort_values("date").iloc[-1]
    result["foreign_ratio"] = float(
        latest.get("ForeignInvestmentSharesRatio", 0.0) or 0.0
    )
    # FinMind Shareholding 主要揭露外資；總持股以外資比率為底線估計，
    # 若日後接入集保庫存可再精準化。
    result["total_ratio"] = float(
        latest.get("ForeignInvestmentSharesRatio", 0.0) or 0.0
    )
    return result
