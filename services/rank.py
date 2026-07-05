"""模組 F：券商級籌碼深度排行 (/rank_join /rank_ratio /rank_breakout)。

三個排行榜皆採「TWSE 全市場快照 + FinMind 個股級精篩」路線，與 /filter
選股引擎 (services/screener.py) 同一套資料來源策略：FinMind 免費版不開放
全市場快照，全市場數據一律走 services/twse.py。

  rank_join     外資+投信今日同步買超 Top 10（張數+金額，金額以今日收盤價估算）
  rank_ratio    外資持股比例日增幅 Top 10（市值 < 100 億中小型股；TWSE 僅
                公開外資持股比例，投信/自營商無全市場持股比例資料，故
                Embed 誠實標示為「外資」而非「三大法人」）
  rank_breakout 帶量突破 Top 10（今日漲幅 > 3% 且成交量 > 5 日均量 3 倍；
                無全市場歷史快照可用，改採全市場粗篩 + FinMind 個股級精篩
                兩段式作法，與 _screen_value/_screen_momentum 同構）

三個排行皆做當日快取，同一天重複查詢零 API 消耗。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from services import finmind, twse

logger = logging.getLogger(__name__)

MAX_ITEMS = 10       # Embed 顯示的排行榜檔數
MAX_DEEP_CHECK = 30   # rank_breakout 進入 FinMind 個股級驗證的候選上限
CONCURRENCY = 3       # 個股級查詢併發閘門，與 screener.py 一致
MARKET_CAP_CEILING = 100 * 1e8  # rank_ratio 中小型股市值上限 (100 億元)


@dataclass
class RankItem:
    ticker: str
    name: str
    industry: str
    score: float
    facts: list[str] = field(default_factory=list)


@dataclass
class RankResult:
    rank_type: str
    data_date: str
    items: list[RankItem]


_rank_cache: dict[str, tuple[date, RankResult]] = {}


# ── /rank_join：外資+投信今日同步買超 ────────────────────────────


async def _rank_join() -> RankResult:
    universe = await twse.get_universe()
    t86_task = twse.fetch_t86(date.today())
    day_all_task = twse.fetch_stock_day_all()
    t86, day_all = await asyncio.gather(t86_task, day_all_task)
    if t86.empty or day_all.empty or not universe:
        return RankResult("join", "", [])
    data_date = str(day_all["date"].iloc[0])

    t86 = t86.copy()
    t86["stock_id"] = t86["stock_id"].astype(str)
    t86 = t86[t86["stock_id"].isin(universe)]
    t86 = t86[(t86["foreign_net"] > 0) & (t86["trust_net"] > 0)]
    if t86.empty:
        return RankResult("join", data_date, [])

    close_by_id = day_all.set_index(day_all["stock_id"].astype(str))["close"]

    items: list[RankItem] = []
    for _, row in t86.iterrows():
        ticker = str(row["stock_id"])
        close = close_by_id.get(ticker)
        if close is None or pd.isna(close):
            continue
        foreign_lots = int(row["foreign_net"] // 1000)
        trust_lots = int(row["trust_net"] // 1000)
        total_lots = foreign_lots + trust_lots
        amount = total_lots * 1000 * float(close)
        name, industry = universe[ticker]
        facts = [
            f"外資買超 {foreign_lots:,} 張、投信買超 {trust_lots:,} 張，合計 {total_lots:,} 張",
            f"合計買超金額約 {amount / 1e8:.2f} 億元（以今日收盤價 {close:.2f} 估算）",
        ]
        items.append(RankItem(ticker, name, industry, amount, facts))

    items.sort(key=lambda i: i.score, reverse=True)
    return RankResult("join", data_date, items[:MAX_ITEMS])
