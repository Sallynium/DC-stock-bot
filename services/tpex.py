"""櫃買中心 (TPEx) 官方數據異步客戶端 — 上櫃三大法人買賣超日報與全市場行情。

模組 H (夜間策略掃描) 的上櫃覆蓋來源。介面對齊 services/twse 的 T86 慣例：
`fetch_inst_days(need)` 回傳 (ISO 日期, DataFrame) 清單、最新在前，
DataFrame 欄位為 stock_id / foreign_net / trust_net (單位: 股)。

端點 (2026-07-12 實測)：
  https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade
  ?type=Daily&sect=EW&date=YYYY/MM/DD&response=json   (西元日期)
回傳 tables[0].fields 有 24 欄且名稱重複 (買進/賣出/買賣超 × 7 組法人)，
解析採固定索引：row[8..10]=外資及陸資合計、row[11..13]=投信；
非交易日 stat 仍為 "ok" 但 data 為空陣列。

行情快照 (2026-08-13 實測)：
  https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes
結構化 OpenAPI，一次回傳全上櫃最新交易日收盤行情；
**不支援日期參數** (帶了也被忽略，永遠回最新一日)，比照 TWSE STOCK_DAY_ALL。

HTTP 層與數字/退避慣例直接沿用 twse (nl_screener 引用 screener 私有函式的
既有跨模組慣例)。
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from services import twse
from services.dailycache import DailyCache
from services.twse import _get_json, _roc_to_iso, _to_num

logger = logging.getLogger(__name__)

WWW_BASE = "https://www.tpex.org.tw/www/zh-tw"
OPENAPI_BASE = "https://www.tpex.org.tw/openapi/v1"

_FIELDS_MIN = 24
_IDX_CODE = 0
_IDX_FOREIGN_NET = 10  # 外資及陸資合計 — 買賣超股數
_IDX_TRUST_NET = 13    # 投信 — 買賣超股數

_quote_cache: DailyCache[pd.DataFrame] = DailyCache()


async def fetch_inst(day: date) -> pd.DataFrame:
    """指定交易日的全市場 (上櫃) 三大法人買賣超日報。

    回傳欄位：stock_id / foreign_net / trust_net (單位：股)；
    非交易日或結構異常回傳空表。
    """
    payload = await _get_json(
        f"{WWW_BASE}/insti/dailyTrade",
        params={
            "type": "Daily",
            "sect": "EW",  # 全部上櫃證券 (不含權證)
            "date": day.strftime("%Y/%m/%d"),
            "response": "json",
        },
    )
    if not payload:
        return pd.DataFrame()
    tables = payload.get("tables") or []
    if not tables:
        return pd.DataFrame()
    table = tables[0]
    fields = table.get("fields") or []
    if len(fields) < _FIELDS_MIN or fields[_IDX_CODE] != "代號":
        logger.error("TPEx 三大法人日報欄位結構變更，實際欄位：%s", fields)
        return pd.DataFrame()

    rows = []
    for row in table.get("data") or []:
        if len(row) < _FIELDS_MIN:
            continue
        foreign_net = _to_num(row[_IDX_FOREIGN_NET])
        trust_net = _to_num(row[_IDX_TRUST_NET])
        if foreign_net is None or trust_net is None:
            continue
        rows.append(
            {
                "stock_id": str(row[_IDX_CODE]).strip(),
                "foreign_net": foreign_net,
                "trust_net": trust_net,
            }
        )
    return pd.DataFrame(rows)


async def fetch_inst_days(need: int, max_back: int = 20) -> list[tuple[str, pd.DataFrame]]:
    """往回收集最近 need 個交易日的上櫃法人日報 (最新在前)。"""
    return await twse._collect_days(fetch_inst, need, max_back)


async def fetch_daily_quotes() -> pd.DataFrame:
    """全上櫃最新交易日收盤行情快照 (帶當日快取)。

    回傳欄位對齊 twse.fetch_stock_day_all：
    stock_id / name / close / change_pct / volume / turnover / date (ISO)。
    """
    cached = _quote_cache.get("quotes")
    if cached is not None:
        return cached
    data = await _get_json(f"{OPENAPI_BASE}/tpex_mainboard_daily_close_quotes")
    if not isinstance(data, list) or not data:
        return pd.DataFrame()
    rows = []
    for item in data:
        close = _to_num(item.get("Close"))
        change = _to_num(item.get("Change"))
        volume = _to_num(item.get("TradingShares"))
        if close is None or change is None or volume is None:
            continue
        prev_close = close - change
        change_pct = (change / prev_close * 100) if prev_close else 0.0
        rows.append(
            {
                "stock_id": str(item.get("SecuritiesCompanyCode", "")).strip(),
                "name": str(item.get("CompanyName", "")).strip(),
                "close": close,
                "change_pct": change_pct,
                "volume": volume,
                "turnover": _to_num(item.get("TransactionAmount")) or 0.0,
                "date": _roc_to_iso(str(item.get("Date", ""))),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        _quote_cache.set("quotes", df)
    return df
