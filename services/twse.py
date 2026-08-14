"""證交所 (TWSE) 官方數據異步客戶端 — 選股引擎的全市場快照來源。

FinMind 免費版不開放「全市場單日快照」查詢 (Sponsor 專屬)，
因此模組 E 的第一階段初篩改走證交所：
  1. OpenAPI (openapi.twse.com.tw)：官方文件化 API，本益比/殖利率/淨值比全表。
  2. rwd JSON 接口 (www.twse.com.tw/rwd)：三大法人買賣超日報 (T86)。
     為結構化 JSON 接口而非網頁爬蟲；本模組每日最多呼叫個位數次、
     帶指數退避，符合 PRD 第 6 節對數據源的禮貌性要求。

注意：涵蓋範圍為「上市」個股；上櫃 (TPEx) 暫不納入初篩。
"""
from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

import aiohttp
import pandas as pd

from services import finmind
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

OPENAPI_BASE = "https://openapi.twse.com.tw/v1"
RWD_BASE = "https://www.twse.com.tw/rwd/zh"
MAX_RETRIES = 3
BASE_BACKOFF_SECONDS = 2.0

# Python 3.13 起 SSL 預設啟用 VERIFY_X509_STRICT，
# 而證交所憑證缺少 Subject Key Identifier 會被拒絕；
# 此處僅關閉「嚴格模式」，憑證鏈驗證與主機名檢查全部保留。
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.verify_flags &= ~ssl.VERIFY_X509_STRICT

_HEADERS = {"User-Agent": "StockMasterBot/1.0 (Discord stock assistant)"}

# 模組級共用 session：_collect_days 一輪最多打 20 個請求，
# 每請求重建 session 會重複 TCP/TLS 握手、也拿不到連線池與 DNS 快取
_session: aiohttp.ClientSession | None = None


def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=_SSL_CTX), headers=_HEADERS
        )
    return _session


async def close_session() -> None:
    """釋放共用連線池 (bot 關閉時呼叫)。"""
    global _session
    if _session is not None:
        await _session.close()
        _session = None


async def _get_json(url: str, params: dict[str, Any] | None = None) -> Any:
    """帶退避重試的 GET，回傳解析後 JSON (失敗時為 None)。"""
    session = _get_session()
    for attempt in range(MAX_RETRIES):
        try:
            async with session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=60)
            ) as resp:
                resp.raise_for_status()
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            # 最後一次失敗不再退避 (沒有下一次了，多睡只是拖慢失敗回報)
            if attempt + 1 == MAX_RETRIES:
                logger.error("TWSE %s 重試 %d 次後仍失敗: %s", url, MAX_RETRIES, exc)
                return None
            sleep_for = BASE_BACKOFF_SECONDS * (2**attempt)
            logger.warning("TWSE 請求異常 (%s): %s，%.1fs 後重試", url, exc, sleep_for)
            await asyncio.sleep(sleep_for)
    return None


def _roc_to_iso(roc: str) -> str:
    """民國日期字串 (如 1150701) → ISO (2026-07-01)。"""
    roc = roc.strip()
    if len(roc) == 7 and roc.isdigit():
        return f"{int(roc[:3]) + 1911}-{roc[3:5]}-{roc[5:7]}"
    return roc


def _to_num(value: Any) -> float | None:
    """證交所數字字串 (含千分位逗號/空值) → float。"""
    text = str(value).replace(",", "").strip()
    if not text or text in ("--", "N/A"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


# 全市場快照當日快取：上游各命令的結果快取以 rank_type/策略為 key，
# 同一天多個命令會各自重抓同一份 ~1MB 快照，這裡在數據層統一擋掉
_snapshot_cache: DailyCache[pd.DataFrame] = DailyCache()


async def fetch_per_snapshot() -> pd.DataFrame:
    """全市場 (上市) 最新本益比/殖利率/股價淨值比快照 (BWIBBU_ALL，帶當日快取)。

    回傳欄位：stock_id / PER / PBR / dividend_yield / date (ISO)。
    """
    cached = _snapshot_cache.get("per")
    if cached is not None:
        return cached
    data = await _get_json(f"{OPENAPI_BASE}/exchangeReport/BWIBBU_ALL")
    if not isinstance(data, list) or not data:
        return pd.DataFrame()
    rows = [
        {
            "stock_id": str(item.get("Code", "")).strip(),
            "PER": _to_num(item.get("PEratio")),
            "PBR": _to_num(item.get("PBratio")),
            "dividend_yield": _to_num(item.get("DividendYield")),
            "date": _roc_to_iso(str(item.get("Date", ""))),
        }
        for item in data
    ]
    df = pd.DataFrame(rows)
    _snapshot_cache.set("per", df)
    return df


async def fetch_stock_day_all() -> pd.DataFrame:
    """全市場最新交易日收盤行情快照 (STOCK_DAY_ALL，帶當日快取)。

    回傳欄位：stock_id / name / close / change_pct / volume / turnover / date (ISO)。
    turnover 為成交金額 (元)，供夜掃在零 FinMind 消耗下做流動性護欄。

    注意：此 OpenAPI 端點固定回傳「最新一個交易日」，不支援 date 參數查詢
    歷史快照（實測帶入歷史日期查詢仍回傳最新資料，參數被忽略）。因此無法
    比照 fetch_t86_days 往回收集歷史全市場快照；需要歷史資料的場景
    (/rank_breakout 的 5 日均量) 改採全市場粗篩 + FinMind 個股級精篩。
    """
    cached = _snapshot_cache.get("day_all")
    if cached is not None:
        return cached
    data = await _get_json(f"{OPENAPI_BASE}/exchangeReport/STOCK_DAY_ALL")
    if not isinstance(data, list) or not data:
        return pd.DataFrame()
    rows = []
    for item in data:
        close = _to_num(item.get("ClosingPrice"))
        change = _to_num(item.get("Change"))
        volume = _to_num(item.get("TradeVolume"))
        if close is None or change is None or volume is None:
            continue
        prev_close = close - change
        change_pct = (change / prev_close * 100) if prev_close else 0.0
        rows.append(
            {
                "stock_id": str(item.get("Code", "")).strip(),
                "name": str(item.get("Name", "")).strip(),
                "close": close,
                "change_pct": change_pct,
                "volume": volume,
                "turnover": _to_num(item.get("TradeValue")) or 0.0,
                "date": _roc_to_iso(str(item.get("Date", ""))),
            }
        )
    df = pd.DataFrame(rows)
    _snapshot_cache.set("day_all", df)
    return df


async def fetch_t86(day: date) -> pd.DataFrame:
    """指定交易日的全市場 (上市) 三大法人買賣超日報 (T86)。

    回傳欄位：stock_id / foreign_net / trust_net (單位：股)；
    非交易日回傳空表。
    """
    payload = await _get_json(
        f"{RWD_BASE}/fund/T86",
        params={
            "date": day.strftime("%Y%m%d"),
            "selectType": "ALLBUT0999",  # 全部 (不含權證/牛熊證)
            "response": "json",
        },
    )
    if not payload or payload.get("stat") != "OK":
        return pd.DataFrame()

    fields: list[str] = payload.get("fields", [])
    try:
        idx_code = fields.index("證券代號")
        idx_foreign = next(
            i for i, f in enumerate(fields)
            if "外陸資買賣超股數" in f or f == "外資買賣超股數"
        )
        idx_trust = fields.index("投信買賣超股數")
    except (ValueError, StopIteration):
        logger.error("T86 欄位結構變更，實際欄位：%s", fields)
        return pd.DataFrame()

    rows = []
    for row in payload.get("data", []):
        foreign_net = _to_num(row[idx_foreign])
        trust_net = _to_num(row[idx_trust])
        if foreign_net is None or trust_net is None:
            continue
        rows.append(
            {
                "stock_id": str(row[idx_code]).strip(),
                "foreign_net": foreign_net,
                "trust_net": trust_net,
            }
        )
    return pd.DataFrame(rows)


async def fetch_qfiis(day: date) -> pd.DataFrame:
    """指定交易日的全市場外資及陸資持股統計快照 (MI_QFIIS)。

    回傳欄位：stock_id / foreign_ratio / shares_outstanding
    (不含 date 欄位，呼叫端已知查詢日期，比照 fetch_t86 的慣例)；
    非交易日回傳空表。
    """
    payload = await _get_json(
        f"{RWD_BASE}/fund/MI_QFIIS",
        params={
            "date": day.strftime("%Y%m%d"),
            # 不帶 selectType 時 TWSE 只回第一個產業分類 (約 8 檔水泥股)，
            # 必須明確要求全市場 (不含權證)，比照 fetch_t86
            "selectType": "ALLBUT0999",
            "response": "json",
        },
    )
    if not payload or payload.get("stat") != "OK":
        return pd.DataFrame()

    fields: list[str] = payload.get("fields", [])
    try:
        idx_code = fields.index("證券代號")
        idx_shares = fields.index("發行股數")
        idx_ratio = fields.index("全體外資及陸資持股比率")
    except ValueError:
        logger.error("MI_QFIIS 欄位結構變更，實際欄位：%s", fields)
        return pd.DataFrame()

    rows = []
    for row in payload.get("data", []):
        shares = _to_num(row[idx_shares])
        ratio = _to_num(row[idx_ratio])
        if shares is None or ratio is None:
            continue
        rows.append(
            {
                "stock_id": str(row[idx_code]).strip(),
                "foreign_ratio": ratio,
                "shares_outstanding": shares,
            }
        )
    return pd.DataFrame(rows)


async def _collect_days(
    fetch_fn: Callable[[date], Awaitable[pd.DataFrame]],
    need: int,
    max_back: int,
    start: date | None = None,
) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的單日快照 (最新在前)。

    - 週六/週日必非交易日，直接跳過不發請求、不延遲。
    - max_back 是往回探測的「日曆天數」上限：台股春節休市最長約 11 個
      日曆天，20 天的視窗確保長假後仍湊得滿 need=5 個交易日。
    - start 供測試注入起始日；正式路徑為今天。
    """
    days: list[tuple[str, pd.DataFrame]] = []
    probe = start or date.today()
    for _ in range(max_back):
        if probe.weekday() < 5:
            df = await fetch_fn(probe)
            if not df.empty:
                days.append((probe.isoformat(), df))
                if len(days) >= need:
                    break  # 收滿即停，不再多等禮貌性間隔
            # 禮貌性間隔，避免對證交所連續密集請求
            await asyncio.sleep(1.5)
        probe -= timedelta(days=1)
    return days


async def fetch_t86_days(need: int, max_back: int = 20) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的 T86 日報 (最新在前)。"""
    return await _collect_days(fetch_t86, need, max_back)


async def fetch_qfiis_days(need: int, max_back: int = 20) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的 MI_QFIIS 快照 (最新在前)。"""
    return await _collect_days(fetch_qfiis, need, max_back)


_COMMON_STOCK_RE = r"\d{4}"
_EXCLUDED_CATEGORIES = ("ETF", "ETN", "Index", "大盤", "受益證券")
_universe_cache: tuple[date, dict[str, tuple[str, str]]] | None = None


async def get_universe() -> dict[str, tuple[str, str]]:
    """全市場普通股股票池 {代號: (名稱, 產業別)}，排除 ETF/ETN/權證/特別股
    (四位數代號且非 00 開頭)。/filter 選股引擎與排行榜命令共用同一份股票池。
    """
    global _universe_cache
    today = date.today()
    if _universe_cache and _universe_cache[0] == today:
        return _universe_cache[1]

    df = await finmind.fetch_all_stock_info()
    if df.empty or "stock_id" not in df.columns:
        return {}
    df = df.drop_duplicates("stock_id")
    sid = df["stock_id"].astype(str)
    mask = (
        sid.str.fullmatch(_COMMON_STOCK_RE)
        & ~sid.str.startswith("00")
        & ~df["industry_category"].astype(str).isin(_EXCLUDED_CATEGORIES)
    )
    universe = {
        code: (name, industry)
        for code, name, industry in zip(
            sid[mask],
            df.loc[mask, "stock_name"].astype(str),
            df.loc[mask, "industry_category"].astype(str),
        )
    }
    if universe:
        _universe_cache = (today, universe)
    logger.info("全市場股票池建立完成：%d 檔普通股", len(universe))
    return universe
