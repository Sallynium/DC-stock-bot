"""模組 F：券商級籌碼深度排行 (/rank_join /rank_ratio /rank_breakout)。

三個排行榜皆採「TWSE 全市場快照 + FinMind 個股級精篩」路線，與 /filter
選股引擎 (services/screener.py) 同一套資料來源策略：FinMind 免費版不開放
全市場快照，全市場數據一律走 services/twse.py。

  rank_join     外資+投信同步買超 Top 10（最近一個 T86 交易日；張數+金額，
                金額以收盤價估算）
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

import pandas as pd

from services import finmind, twse
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

MAX_ITEMS = 10       # Embed 顯示的排行榜檔數
MAX_DEEP_CHECK = 30   # rank_breakout 進入 FinMind 個股級驗證的候選上限
CONCURRENCY = 3       # 個股級查詢併發閘門，與 screener.py 一致
MARKET_CAP_CEILING = 100 * 1e8  # 中小型股市值上限 (100 億元)，由 _rank_ratio() 使用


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


_rank_cache: DailyCache[RankResult] = DailyCache()


async def run_rank(rank_type: str) -> RankResult:
    """執行排行榜查詢 (帶當日快取，15:30 盤後發布線見 DailyCache)。
    rank_type ∈ {join, ratio, breakout}。"""
    cached = _rank_cache.get(rank_type)
    if cached is not None:
        return cached

    runner = {
        "join": _rank_join,
        "ratio": _rank_ratio,
        "breakout": _rank_breakout,
    }[rank_type]
    result = await runner()
    # data_date 非空代表數據源正常 (即使真的沒有標的通過也可快取)；
    # 空字串代表取得失敗，不快取，讓使用者可立即重試
    if result.items or result.data_date:
        _rank_cache.set(rank_type, result)
    return result


def build_theme_context(result: RankResult, rank_label: str) -> str:
    """把排行榜結果打包成 Gemini 資金流向解析用的 Context Vector。"""
    lines = [
        f"排行榜類型：{rank_label}",
        f"數據基準日：{result.data_date}",
        f"前 {len(result.items)} 檔名單：",
    ]
    for idx, item in enumerate(result.items, 1):
        lines.append(
            f"{idx}. 【{item.ticker} {item.name}】產業別：{item.industry}；"
            + "；".join(item.facts)
        )
    return "\n".join(lines)


# ── /rank_join：外資+投信今日同步買超 ────────────────────────────


async def _rank_join() -> RankResult:
    # 往回找最近一個有 T86 日報的交易日：週末/假日/盤後發布前直接查「今天」
    # 只會拿到空表，讓使用者誤以為「沒有標的通過篩選」。
    # 股票池 (FinMind) 與 TWSE 快照互相獨立，併發抓取
    universe, t86_days, day_all = await asyncio.gather(
        twse.get_universe(), twse.fetch_t86_days(need=1), twse.fetch_stock_day_all()
    )
    if not t86_days or day_all.empty or not universe:
        return RankResult("join", "", [])
    data_date, t86 = t86_days[0]
    snapshot_date = str(day_all["date"].iloc[0])
    if snapshot_date != data_date:
        logger.warning(
            "rank_join 的 T86 日報 (%s) 與收盤快照 (%s) 日期不一致，金額以最近收盤價估算",
            data_date, snapshot_date,
        )

    t86 = t86.copy()
    t86["stock_id"] = t86["stock_id"].astype(str)
    t86 = t86[t86["stock_id"].isin(universe)]
    t86 = t86[(t86["foreign_net"] > 0) & (t86["trust_net"] > 0)]
    if t86.empty:
        return RankResult("join", data_date, [])

    day_all = day_all.drop_duplicates("stock_id", keep="last")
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
            f"合計買超金額約 {amount / 1e8:.2f} 億元（以收盤價 {close:.2f} 估算）",
        ]
        items.append(RankItem(ticker, name, industry, amount, facts))

    items.sort(key=lambda i: i.score, reverse=True)
    return RankResult("join", data_date, items[:MAX_ITEMS])


# ── /rank_ratio：外資持股比例日增幅（市值 < 100 億） ──────────────


async def _rank_ratio() -> RankResult:
    universe, qfiis_days, day_all = await asyncio.gather(
        twse.get_universe(), twse.fetch_qfiis_days(need=2), twse.fetch_stock_day_all()
    )
    if len(qfiis_days) < 2 or day_all.empty or not universe:
        # 湊不滿 2 個交易日屬「數據不足」而非「沒有標的通過」，
        # data_date 留空以標記失敗 (不快取、cog 顯示數據源異常訊息)
        return RankResult("ratio", "", [])
    data_date, today_df = qfiis_days[0]
    _, prev_df = qfiis_days[1]

    today_df = today_df.copy()
    today_df["stock_id"] = today_df["stock_id"].astype(str)
    today_df = today_df[today_df["stock_id"].isin(universe)]

    prev_df = prev_df.drop_duplicates("stock_id", keep="last")
    day_all = day_all.drop_duplicates("stock_id", keep="last")
    prev_ratio = prev_df.set_index(prev_df["stock_id"].astype(str))["foreign_ratio"]
    close_by_id = day_all.set_index(day_all["stock_id"].astype(str))["close"]

    items: list[RankItem] = []
    for _, row in today_df.iterrows():
        ticker = str(row["stock_id"])
        prev = prev_ratio.get(ticker)
        close = close_by_id.get(ticker)
        if prev is None or pd.isna(prev) or close is None or pd.isna(close):
            continue
        market_cap = float(row["shares_outstanding"]) * float(close)
        if market_cap <= 0 or market_cap >= MARKET_CAP_CEILING:
            continue
        delta = float(row["foreign_ratio"]) - float(prev)
        if delta <= 0:
            continue
        name, industry = universe[ticker]
        facts = [
            f"外資持股比例 {row['foreign_ratio']:.2f}%，較前一交易日 {delta:+.2f} 個百分點",
            f"市值約 {market_cap / 1e8:.1f} 億元（中小型股）",
        ]
        items.append(RankItem(ticker, name, industry, delta, facts))

    items.sort(key=lambda i: i.score, reverse=True)
    return RankResult("ratio", data_date, items[:MAX_ITEMS])


# ── /rank_breakout：帶量突破（全市場粗篩 + FinMind 個股精篩） ─────


async def _rank_breakout() -> RankResult:
    universe, day_all = await asyncio.gather(
        twse.get_universe(), twse.fetch_stock_day_all()
    )
    if day_all.empty or not universe:
        return RankResult("breakout", "", [])
    day_all = day_all.drop_duplicates("stock_id", keep="last")
    data_date = str(day_all["date"].iloc[0])

    df = day_all.copy()
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[df["stock_id"].isin(universe)]
    df = df[df["change_pct"] > 3]
    if df.empty:
        return RankResult("breakout", data_date, [])
    shortlist = df.sort_values("change_pct", ascending=False).head(MAX_DEEP_CHECK)

    sem = asyncio.Semaphore(CONCURRENCY)
    date_mismatch = 0

    async def check(row: pd.Series) -> RankItem | None:
        nonlocal date_mismatch
        ticker = str(row["stock_id"])
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=15)
        if price.empty or len(price) < 6:
            return None
        price = price.sort_values("date").reset_index(drop=True)
        if str(price["date"].iloc[-1]) != data_date:
            # FinMind 資料落後 TWSE 一天時，「前 5 日」視窗會悄悄偏移，
            # 算出的均量基準就不是真正的今日對比，寧可跳過也不要給錯誤訊號。
            date_mismatch += 1
            return None
        prior_5 = price["volume"].astype(float).iloc[-6:-1]
        avg5 = float(prior_5.mean())
        if avg5 <= 0:
            return None
        today_volume = float(row["volume"])
        ratio = today_volume / avg5
        if ratio <= 3:
            return None
        name, industry = universe[ticker]
        facts = [
            f"今日成交量為 5 日均量的 {ratio:.1f} 倍",
            f"今日漲幅 {row['change_pct']:+.2f}%",
        ]
        return RankItem(ticker, name, industry, ratio, facts)

    # return_exceptions=True：單一候選檢查失敗只捨棄該檔，不讓整份排行榜陪葬
    results = await asyncio.gather(
        *(check(row) for _, row in shortlist.iterrows()), return_exceptions=True
    )
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("rank_breakout 個股深度檢查失敗，已跳過該檔：%s", r)
    items = sorted(
        (i for i in results if isinstance(i, RankItem)),
        key=lambda i: i.score,
        reverse=True,
    )
    # 過半候選因 FinMind/TWSE 日期不一致被跳過 (常見於 13:30 收盤後至
    # 15:30 快照換版前的窗口)：屬數據源時間差而非「無標的通過」。
    # spec 寫「整批」，用過半門檻是要涵蓋混合失敗 (少數檔另因歷史不足被跳過)。
    shortlist_size = len(shortlist)
    if not items and shortlist_size and date_mismatch >= (shortlist_size + 1) // 2:
        logger.warning(
            "rank_breakout %d/%d 檔候選因日期不一致跳過，回報數據源異常",
            date_mismatch, shortlist_size,
        )
        return RankResult("breakout", "", [])
    return RankResult("breakout", data_date, items[:MAX_ITEMS])
