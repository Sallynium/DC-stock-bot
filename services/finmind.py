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

# 模組級共用 session：選股/夜掃一輪最多打數十個個股級請求，
# 每請求重建 session 會重複 TCP/TLS 握手、也拿不到連線池與 DNS 快取
_session: aiohttp.ClientSession | None = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession()
    return _session


async def close_session() -> None:
    """釋放共用連線池 (bot 關閉時呼叫)。"""
    global _session
    if _session is not None:
        await _session.close()
        _session = None


async def _request(
    dataset: str,
    data_id: str | None,
    start_date: str,
    end_date: str | None = None,
    timeout_seconds: float = 30,
) -> pd.DataFrame:
    """帶指數退避的 FinMind 請求，回傳 DataFrame (失敗時為空表)。

    data_id 為 None 時不帶該參數 → 回傳全市場數據。
    注意：多數 dataset 的全市場查詢為 Sponsor 等級專屬 (免費版回 400)，
    免費版僅 TaiwanStockInfo 等少數 dataset 可用。
    """
    params: dict[str, Any] = {
        "dataset": dataset,
        "start_date": start_date,
    }
    # 只有明確傳 None 才代表全市場查詢；空字串 ticker 必須照常帶上 (讓 API
    # 回錯誤)，否則 "" 會被靜默升級成全市場查詢、燒配額並拿到錯誤資料
    if data_id is not None:
        params["data_id"] = data_id
    if end_date:
        params["end_date"] = end_date
    if config.FINMIND_API_KEY:
        params["token"] = config.FINMIND_API_KEY

    session = _get_session()
    for attempt in range(MAX_RETRIES):
        try:
            async with session.get(BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=timeout_seconds)) as resp:
                # 429 = rate limit；402 = 免費版配額用盡 —— 兩者都是
                # 「暫時性」限制，退避重試而非當成永久錯誤立即放棄
                if resp.status in (402, 429):
                    # 最後一次仍被限流 → 不再退避，直接交給迴圈後的失敗回報
                    if attempt + 1 == MAX_RETRIES:
                        break
                    sleep_for = BASE_BACKOFF_SECONDS * (2**attempt)
                    logger.warning(
                        "FinMind HTTP %d 配額/流量限制 (%s)，退避 %.1fs 後重試",
                        resp.status, dataset, sleep_for,
                    )
                    await asyncio.sleep(sleep_for)
                    continue
                if 400 <= resp.status < 500:
                    # 權限不足/參數錯誤等永久性錯誤，重試無意義
                    detail = ""
                    try:
                        detail = (await resp.json()).get("msg", "")
                    except Exception:
                        pass
                    logger.error(
                        "FinMind %s (%s) 拒絕請求 HTTP %d: %s",
                        dataset, data_id, resp.status, detail,
                    )
                    return pd.DataFrame()
                resp.raise_for_status()
                payload = await resp.json()
                return pd.DataFrame(payload.get("data", []))
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            # aiohttp 總逾時拋出的是 asyncio.TimeoutError (非 ClientError 子類)，
            # 不攔截會直接炸出重試迴圈、讓整個 slash command 掛死
            if attempt + 1 == MAX_RETRIES:
                logger.warning("FinMind 請求異常 (%s): %s", dataset, exc)
                break  # 最後一次失敗不再退避，直接回報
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


async def fetch_all_stock_info() -> pd.DataFrame:
    """全市場個股基本資料 (代號/名稱/產業別)，供選股引擎建立股票池。"""
    return await _request("TaiwanStockInfo", None, "2020-01-01", timeout_seconds=90)


async def fetch_financial_statements(ticker: str, days: int = 450) -> pd.DataFrame:
    """綜合損益表 (長格式)，預設抓約 15 個月以涵蓋近 4~5 季 EPS。"""
    start = (date.today() - timedelta(days=days)).isoformat()
    return await _request("TaiwanStockFinancialStatements", ticker, start)


async def fetch_dividend(ticker: str, years: int = 6) -> pd.DataFrame:
    """股利政策 (現金/股票股利與所屬年度)，供存股型策略驗證連續配息。"""
    start = (date.today() - timedelta(days=years * 366)).isoformat()
    return await _request("TaiwanStockDividend", ticker, start)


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
