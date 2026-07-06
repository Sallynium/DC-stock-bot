"""模組 E：AI 智能選股三強 — 量化多因子初篩引擎。

三種策略因子 (硬指標由 Pandas 刷人，最終決選交給 Gemini)：
  value    價值型   本益比 < 15 + 推算 ROE > 15% + 近四季 EPS 連續為正
  momentum 籌碼動能 外資+投信連 5 個交易日同步買超 + 站上均線且 MA5>MA20>MA60
  dividend 存股型   現金殖利率 > 5% + 連續 5 年配發現金股利 + 最新營收 YoY 為正

免費額度設計原則 (FinMind 免費版不開放全市場快照，Sponsor 專屬)：
  1. 第一階段全市場硬指標改用「證交所官方數據」(services/twse)：
     本益比/殖利率/淨值比走 OpenAPI、三大法人買賣超走 T86 日報，
     1~5 個請求即可掃完全上市個股，刷掉 95% 標的。
  2. ROE 以 PBR / PER 推算 (P/B ÷ P/E = E/B)，免財報請求即可全市場估算。
  3. 只對倖存的前 MAX_DEEP_CHECK 檔做 FinMind 個股級深度驗證
     (財報 EPS / 股利政策 / 歷史均線)，受併發閘門保護。
  4. 初篩結果做當日快取，同一天重複查詢零 API 消耗。

涵蓋範圍：上市 (TWSE) 普通股；上櫃暫不納入。
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from services import finmind, indicators, twse
from services.dailycache import DailyCache

logger = logging.getLogger(__name__)

MAX_FINALISTS = 15   # 交給 Gemini 決選的候選上限 (防 Token 爆量)
MAX_DEEP_CHECK = 25  # 進入個股級 API 驗證的上限 (免費額度保護)
CONCURRENCY = 3      # 個股級查詢併發閘門 (避免觸發 429)


@dataclass
class Candidate:
    ticker: str
    name: str
    score: float
    facts: list[str] = field(default_factory=list)


@dataclass
class ScreenResult:
    strategy: str
    data_date: str            # 快照數據基準日
    passed_first_stage: int   # 通過全市場硬指標的檔數
    candidates: list[Candidate]


# 當日快取：免費版額度下，同策略一天只跑一次全市場掃描
_screen_cache: DailyCache[ScreenResult] = DailyCache()


async def run_screen(strategy: str) -> ScreenResult:
    """執行策略初篩 (帶當日快取，15:30 盤後發布線見 DailyCache)。
    strategy ∈ {value, momentum, dividend}。"""
    cached = _screen_cache.get(strategy)
    if cached is not None:
        return cached

    runner = {
        "value": _screen_value,
        "momentum": _screen_momentum,
        "dividend": _screen_dividend,
    }[strategy]
    result = await runner()
    # data_date 非空代表數據源正常 (真沒標的通過也可快取，免得整天重掃燒配額)；
    # 空字串代表取得失敗，不快取，讓使用者可立即重試
    if result.candidates or result.data_date:
        _screen_cache.set(strategy, result)
    return result


def build_filter_context(result: ScreenResult, strategy_label: str, rule_text: str) -> str:
    """把初篩候選打包成 Gemini 決選用的 Context Vector。"""
    lines = [
        f"篩選策略：{strategy_label}（量化硬指標：{rule_text}）",
        f"數據基準日：{result.data_date}",
        f"全市場共 {result.passed_first_stage} 檔通過硬指標，"
        f"以下為因子分數最高的 {len(result.candidates)} 檔候選清單：",
    ]
    for idx, c in enumerate(result.candidates, 1):
        lines.append(f"{idx}. 【{c.ticker} {c.name}】" + "；".join(c.facts))
    return "\n".join(lines)


def _collect_candidates(results: list, label: str) -> list[Candidate]:
    """整理深度檢查結果：例外記 log 後跳過該檔（不讓整批陪葬），
    其餘依因子分數排序取前 MAX_FINALISTS。"""
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("%s 個股深度檢查失敗，已跳過該檔：%s", label, r)
    return sorted(
        (c for c in results if isinstance(c, Candidate)),
        key=lambda c: c.score,
        reverse=True,
    )[:MAX_FINALISTS]


# ── 策略 A：價值型 ──────────────────────────────────────────────


async def _screen_value() -> ScreenResult:
    # 股票池 (FinMind) 與 TWSE 快照互相獨立，併發抓取
    universe, per_df = await asyncio.gather(
        twse.get_universe(), twse.fetch_per_snapshot()
    )
    if per_df.empty or not universe:
        return ScreenResult("value", "", 0, [])
    data_date = str(per_df["date"].iloc[0])

    df = per_df.copy()
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[df["stock_id"].isin(universe)]
    df["PER"] = pd.to_numeric(df["PER"], errors="coerce")
    df["PBR"] = pd.to_numeric(df["PBR"], errors="coerce")
    df = df[(df["PER"] > 0) & (df["PER"] < 15) & (df["PBR"] > 0)]
    # ROE ≈ PBR / PER × 100 (P/B ÷ P/E = E/B)，零額外請求的全市場估算
    df["roe_est"] = df["PBR"] / df["PER"] * 100
    df = df[df["roe_est"] > 15]
    passed_first = len(df)
    shortlist = df.sort_values("roe_est", ascending=False).head(MAX_DEEP_CHECK)

    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(row: pd.Series) -> Candidate | None:
        ticker = str(row["stock_id"])
        async with sem:
            fs = await finmind.fetch_financial_statements(ticker)
        eps = _quarterly_eps(fs)
        if len(eps) < 4 or any(v <= 0 for v in eps[-4:]):
            return None
        facts = [
            f"本益比 {row['PER']:.1f} 倍、股價淨值比 {row['PBR']:.2f}",
            f"推算近四季 ROE 約 {row['roe_est']:.1f}%",
            f"近四季單季 EPS：{'、'.join(f'{v:.2f}' for v in eps[-4:])} 元，連續獲利",
        ]
        return Candidate(ticker, universe[ticker][0], float(row["roe_est"]), facts)

    results = await asyncio.gather(
        *(check(row) for _, row in shortlist.iterrows()), return_exceptions=True
    )
    candidates = _collect_candidates(results, "value")
    return ScreenResult("value", data_date, passed_first, candidates)


def _quarterly_eps(fs: pd.DataFrame) -> list[float]:
    """從綜合損益表長格式中萃取按季排序的 EPS 序列。"""
    if fs.empty or "type" not in fs.columns:
        return []
    eps = fs[fs["type"] == "EPS"].sort_values("date")
    return [float(v) for v in pd.to_numeric(eps["value"], errors="coerce").dropna()]


# ── 策略 B：籌碼動能型 ──────────────────────────────────────────


async def _screen_momentum() -> ScreenResult:
    universe, days = await asyncio.gather(
        twse.get_universe(), twse.fetch_t86_days(need=5)
    )
    if len(days) < 5 or not universe:
        # 湊不滿 5 個交易日屬「數據不足」而非「沒有標的通過」，
        # data_date 留空以標記失敗 (不快取、cog 顯示數據源異常訊息)
        return ScreenResult("momentum", "", 0, [])
    data_date = days[0][0]

    foreign_frames = [
        df.set_index(df["stock_id"].astype(str))["foreign_net"] for _, df in days
    ]
    trust_frames = [
        df.set_index(df["stock_id"].astype(str))["trust_net"] for _, df in days
    ]

    # 外資與投信「每一天」皆為淨買超才過關
    tickers = set(universe)
    for series in foreign_frames + trust_frames:
        tickers &= set(series[series > 0].index)
    passed_first = len(tickers)

    total_net = {
        t: sum(float(s.get(t, 0)) for s in foreign_frames + trust_frames)
        for t in tickers
    }
    shortlist = sorted(tickers, key=lambda t: total_net[t], reverse=True)[:MAX_DEEP_CHECK]

    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(ticker: str) -> Candidate | None:
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=120)
        if price.empty or len(price) < 60:
            return None
        # 防禦性排序：均線與「最新收盤」都假設列序即時序，
        # 與 _rank_breakout / daily_report 的既有慣例一致
        price = price.sort_values("date").reset_index(drop=True)
        closes = price["close"].astype(float)
        ma5 = float(indicators.moving_average(closes, 5).iloc[-1])
        ma20 = float(indicators.moving_average(closes, 20).iloc[-1])
        ma60 = float(indicators.moving_average(closes, 60).iloc[-1])
        last = float(closes.iloc[-1])
        if pd.isna(ma60) or not (last > ma5 > ma20 > ma60):
            return None
        foreign_lots = int(sum(float(s.get(ticker, 0)) for s in foreign_frames) // 1000)
        trust_lots = int(sum(float(s.get(ticker, 0)) for s in trust_frames) // 1000)
        facts = [
            f"外資近 5 日合計買超 {foreign_lots:+,} 張、投信 {trust_lots:+,} 張，連 5 日同步敲進",
            f"收盤 {last:.2f} 站上所有均線，MA5 {ma5:.2f} > MA20 {ma20:.2f} > MA60 {ma60:.2f} 多頭排列",
        ]
        return Candidate(ticker, universe[ticker][0], total_net[ticker], facts)

    results = await asyncio.gather(
        *(check(t) for t in shortlist), return_exceptions=True
    )
    candidates = _collect_candidates(results, "momentum")
    return ScreenResult("momentum", data_date, passed_first, candidates)


# ── 策略 C：高殖利率存股型 ──────────────────────────────────────


async def _screen_dividend() -> ScreenResult:
    universe, per_df = await asyncio.gather(
        twse.get_universe(), twse.fetch_per_snapshot()
    )
    if per_df.empty or not universe:
        return ScreenResult("dividend", "", 0, [])
    data_date = str(per_df["date"].iloc[0])

    df = per_df.copy()
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[df["stock_id"].isin(universe)]
    df["dividend_yield"] = pd.to_numeric(df["dividend_yield"], errors="coerce")
    df = df[df["dividend_yield"] > 5]
    passed_first = len(df)
    shortlist = df.sort_values("dividend_yield", ascending=False).head(MAX_DEEP_CHECK)

    # 近 5 個「完整年度」皆須配發現金股利 (當年度股利多半尚未公告，不列入)
    this_year = date.today().year
    need_years = {this_year - i for i in range(1, 6)}
    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(row: pd.Series) -> Candidate | None:
        ticker = str(row["stock_id"])
        async with sem:
            div = await finmind.fetch_dividend(ticker)
        if not need_years <= _cash_dividend_years(div):
            return None
        async with sem:
            rev = await finmind.fetch_month_revenue(ticker, months=14)
        yoy = _latest_revenue_yoy(rev)
        if yoy is None or yoy <= 0:
            return None
        facts = [
            f"現金股利殖利率 {row['dividend_yield']:.2f}%",
            f"連續 5 年 ({min(need_years)}–{max(need_years)}) 皆配發現金股利",
            f"最新月營收年增率 (YoY) {yoy:+.1f}%",
        ]
        return Candidate(ticker, universe[ticker][0], float(row["dividend_yield"]), facts)

    results = await asyncio.gather(
        *(check(row) for _, row in shortlist.iterrows()), return_exceptions=True
    )
    candidates = _collect_candidates(results, "dividend")
    return ScreenResult("dividend", data_date, passed_first, candidates)


def _cash_dividend_years(div: pd.DataFrame) -> set[int]:
    """回傳「有配發現金股利」的股利所屬年度集合。"""
    if div.empty or "year" not in div.columns:
        return set()
    cash_cols = [
        c
        for c in ("CashEarningsDistribution", "CashStatutorySurplus", "CashCapitalReserve")
        if c in div.columns
    ]
    if not cash_cols:
        return set()
    years: set[int] = set()
    for _, row in div.iterrows():
        # NaN 是 truthy，`row.get(c) or 0` 擋不住缺值 —— 一格 NaN 會讓整年
        # 加總變 NaN、`> 0` 為 False，真有配息的年度被靜默丟棄
        total = sum(
            float(v)
            for c in cash_cols
            if not pd.isna(v := pd.to_numeric(row.get(c), errors="coerce"))
        )
        match = re.search(r"\d{4}", str(row["year"]))
        if match and total > 0:
            years.add(int(match.group()))
    return years


def _latest_revenue_yoy(rev: pd.DataFrame) -> float | None:
    """最新一個月營收的年增率 (%)；資料不足時回傳 None。"""
    if rev.empty or "revenue" not in rev.columns:
        return None
    rev = rev.sort_values(["revenue_year", "revenue_month"]).reset_index(drop=True)
    last = rev.iloc[-1]
    same_month = rev[
        (rev["revenue_year"] == last["revenue_year"] - 1)
        & (rev["revenue_month"] == last["revenue_month"])
    ]
    if same_month.empty:
        return None
    base = float(same_month["revenue"].iloc[0])
    if base <= 0:
        return None
    return (float(last["revenue"]) / base - 1) * 100
