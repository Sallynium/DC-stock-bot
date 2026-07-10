"""模組 G：/推薦 自然語言選股 — 白名單因子 DSL 執行引擎。

三段式架構的第 2 段 (spec: docs/superpowers/specs/2026-07-10-nl-screening-design.md)：
  1. Gemini structured output 把白話翻成 DSL (services/gemini_ai.translate_screen_query)
  2. 本模組驗證 DSL 並對 TWSE/FinMind 現有管線做向量化篩選 (parse_query + execute)
  3. Gemini 對候選前 15 檔決選 N 檔 (services/gemini_ai.pick_top)

FACTORS registry 是單一事實來源：翻譯 schema 的因子 enum、因子選單訊息、
執行引擎的欄位計算全部由此生成，AI 無法引用白名單以外的數據。

涵蓋範圍：上市普通股 (快照數據源皆為 TWSE)。深度因子僅驗證初篩前 30 檔。
"""
from __future__ import annotations

import asyncio
import logging
import operator
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from services import finmind, indicators, twse
from services.screener import _latest_revenue_yoy, _quarterly_eps

logger = logging.getLogger(__name__)

MAX_CANDIDATES = 15   # 交給 Gemini 決選的候選上限
MAX_DEEP_CHECK = 30   # 深度因子逐檔驗證的上限 (FinMind 免費額度保護)
CONCURRENCY = 3       # 個股級查詢併發閘門，與 screener.py 一致
STREAK_WINDOW = 5     # 連續買超天數的觀察視窗 (交易日)


@dataclass(frozen=True)
class Factor:
    layer: str        # "snapshot" (全市場向量化) | "deep" (FinMind 逐檔)
    kind: str         # "number" | "string" | "bool"
    description: str  # 中文語義含單位，供翻譯 prompt 與因子選單


FACTORS: dict[str, Factor] = {
    "close": Factor("snapshot", "number", "收盤價（元）"),
    "change_pct": Factor("snapshot", "number", "今日漲跌幅（%）"),
    "volume_lots": Factor("snapshot", "number", "今日成交量（張）"),
    "market_cap": Factor("snapshot", "number", "市值（億元）"),
    "per": Factor("snapshot", "number", "本益比（倍）"),
    "pbr": Factor("snapshot", "number", "股價淨值比（倍）"),
    "dividend_yield": Factor("snapshot", "number", "現金殖利率（%）"),
    "foreign_net_lots": Factor("snapshot", "number", "外資買賣超（張，依 t86_days 累計，負值為賣超）"),
    "trust_net_lots": Factor("snapshot", "number", "投信買賣超（張，依 t86_days 累計，負值為賣超）"),
    "foreign_trust_gap_lots": Factor("snapshot", "number", "外資與投信買賣超差距的絕對值（張）"),
    "foreign_buy_streak": Factor("snapshot", "number", "外資連續買超天數（0-5）"),
    "trust_buy_streak": Factor("snapshot", "number", "投信連續買超天數（0-5）"),
    "foreign_ratio": Factor("snapshot", "number", "外資持股比例（%）"),
    "foreign_ratio_delta": Factor("snapshot", "number", "外資持股比例較前一交易日增減（百分點）"),
    "industry": Factor("snapshot", "string", "產業別（如：半導體業、航運業）"),
    "ma_bullish": Factor("deep", "bool", "均線多頭排列（收盤 > MA5 > MA20 > MA60）"),
    "volume_ratio_5d": Factor("deep", "number", "今日成交量為前 5 日均量的倍數"),
    "revenue_yoy": Factor("deep", "number", "最新月營收年增率（%）"),
    "eps_positive_quarters": Factor("deep", "number", "近四季 EPS 為正的季數（0-4）"),
}

OPS = {
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "==": operator.eq,
    "!=": operator.ne,
}
_EQUALITY_ONLY_OPS = ("==", "!=")

# 因子 → 需要的數據源分組
_T86_FACTORS = {
    "foreign_net_lots", "trust_net_lots", "foreign_trust_gap_lots",
    "foreign_buy_streak", "trust_buy_streak",
}
_STREAK_FACTORS = {"foreign_buy_streak", "trust_buy_streak"}
_QFIIS_FACTORS = {"foreign_ratio", "foreign_ratio_delta", "market_cap"}
_BWIBBU_FACTORS = {"per", "pbr", "dividend_yield"}


class QueryParseError(ValueError):
    """DSL 無法對應可用因子時拋出，訊息可直接展示給使用者。"""


@dataclass(frozen=True)
class Condition:
    factor: str
    op: str
    value: float | str | bool


@dataclass(frozen=True)
class ScreenQuery:
    filters: tuple[Condition, ...]
    sort_factor: str
    sort_desc: bool
    t86_days: int
    interpretation: str
    unsupported: tuple[str, ...]


@dataclass
class Candidate:
    ticker: str
    name: str
    industry: str
    facts: list[str] = field(default_factory=list)


@dataclass
class ScreenOutcome:
    data_date: str          # 空字串 = 數據源取得失敗 (呼叫端須區分於 0 檔通過)
    passed: int             # 通過全部條件的檔數 (取前 15 檔之前)
    candidates: list[Candidate]
    deep_note: str = ""     # 深度因子的前 30 檔驗證註記


def parse_query(raw: dict) -> ScreenQuery:
    """驗證 Gemini 翻譯輸出。schema 中 value 一律為字串，這裡依因子型別轉型。"""
    if not isinstance(raw, dict):
        raise QueryParseError("翻譯結果不是合法物件")

    sort_raw = raw.get("sort") or {}
    sort_factor = str(sort_raw.get("factor", "")).strip()
    if sort_factor not in FACTORS:
        raise QueryParseError(f"排序因子無法對應：{sort_factor or '(未提供)'}")
    sort_desc = str(sort_raw.get("direction", "desc")).strip().lower() != "asc"

    filters: list[Condition] = []
    for item in raw.get("filters") or []:
        factor = str(item.get("factor", "")).strip()
        op = str(item.get("op", "")).strip()
        spec = FACTORS.get(factor)
        if spec is None:
            raise QueryParseError(f"篩選因子無法對應：{factor or '(空白)'}")
        if op not in OPS:
            raise QueryParseError(f"不支援的比較運算：{op or '(空白)'}")
        if spec.kind != "number" and op not in _EQUALITY_ONLY_OPS:
            raise QueryParseError(f"因子「{spec.description}」只支援等於/不等於比較")
        filters.append(Condition(factor, op, _coerce_value(spec, item.get("value"))))

    try:
        t86_days = int(raw.get("t86_days") or 1)
    except (TypeError, ValueError):
        t86_days = 1
    t86_days = min(max(t86_days, 1), 5)

    unsupported = tuple(
        str(u).strip() for u in (raw.get("unsupported") or []) if str(u).strip()
    )
    return ScreenQuery(
        filters=tuple(filters),
        sort_factor=sort_factor,
        sort_desc=sort_desc,
        t86_days=t86_days,
        interpretation=str(raw.get("interpretation", "")).strip(),
        unsupported=unsupported,
    )


def _coerce_value(spec: Factor, raw_value) -> float | str | bool:
    text = str(raw_value).strip()
    if spec.kind == "number":
        try:
            return float(text.replace(",", ""))
        except ValueError:
            raise QueryParseError(f"「{spec.description}」的比較值不是數字：{text}") from None
    if spec.kind == "bool":
        lowered = text.lower()
        if lowered in ("true", "1", "yes", "是"):
            return True
        if lowered in ("false", "0", "no", "否"):
            return False
        raise QueryParseError(f"「{spec.description}」的比較值必須是 true/false：{text}")
    if not text:
        raise QueryParseError(f"「{spec.description}」的比較值不可為空")
    return text


def factor_menu() -> str:
    """可用因子選單（給「條件無法對應」的回覆訊息，由 FACTORS 生成）。"""
    lines = ["📋 可用的篩選因子："]
    for spec in FACTORS.values():
        tag = "（深度：僅驗證初篩前 30 檔）" if spec.layer == "deep" else ""
        lines.append(f"- {spec.description}{tag}")
    return "\n".join(lines)


def build_context(query: ScreenQuery, outcome: ScreenOutcome) -> str:
    """把篩選結果打包成 Gemini 決選用的 Context Vector。"""
    lines = [
        f"使用者的選股條件解讀：{query.interpretation}",
        f"數據基準日：{outcome.data_date}",
        f"全市場共 {outcome.passed} 檔通過條件，"
        f"以下為排序最前的 {len(outcome.candidates)} 檔候選：",
    ]
    for idx, c in enumerate(outcome.candidates, 1):
        lines.append(
            f"{idx}. 【{c.ticker} {c.name}】產業別：{c.industry}；" + "；".join(c.facts)
        )
    return "\n".join(lines)


# ── 執行引擎 ────────────────────────────────────────────────────


async def execute(query: ScreenQuery) -> ScreenOutcome:
    """依 DSL 用到的因子 lazy 抓數據 → 向量化過濾 → 深度驗證 → 排序取候選。"""
    used = {c.factor for c in query.filters} | {query.sort_factor}

    need_t86 = bool(used & _T86_FACTORS)
    t86_need_days = STREAK_WINDOW if used & _STREAK_FACTORS else query.t86_days
    need_qfiis = bool(used & _QFIIS_FACTORS)
    qfiis_need_days = 2 if "foreign_ratio_delta" in used else 1
    need_bwibbu = bool(used & _BWIBBU_FACTORS)

    # t86 與 bwibbu 一律抓：即使條件沒用到，也固定附進決選 context 當基本盤
    # (皆為當日快取快照，重複查詢零額度消耗)。條件沒用到時視為 enrichment，
    # 抓不到只略過附加數據、不讓整筆查詢失敗。
    tasks: dict = {
        "universe": twse.get_universe(),
        "day_all": twse.fetch_stock_day_all(),
        "t86": twse.fetch_t86_days(need=t86_need_days if need_t86 else 1),
        "bwibbu": twse.fetch_per_snapshot(),
    }
    if need_qfiis:
        tasks["qfiis"] = twse.fetch_qfiis_days(need=qfiis_need_days)

    keys = list(tasks)
    results = dict(zip(keys, await asyncio.gather(*tasks.values())))

    universe: dict[str, tuple[str, str]] = results["universe"]
    day_all: pd.DataFrame = results["day_all"]
    if not universe or day_all.empty:
        return ScreenOutcome("", 0, [])

    day_all = day_all.drop_duplicates("stock_id", keep="last")
    df = day_all.copy()
    df["stock_id"] = df["stock_id"].astype(str)
    df = df[df["stock_id"].isin(universe)].set_index("stock_id")
    if df.empty:
        return ScreenOutcome("", 0, [])
    data_date = str(df["date"].iloc[0])

    df["volume_lots"] = df["volume"].astype(float) / 1000
    df["industry"] = [universe[t][1] for t in df.index]

    bw: pd.DataFrame = results["bwibbu"]
    if need_bwibbu and bw.empty:
        return ScreenOutcome("", 0, [])
    if not bw.empty:
        bw = bw.drop_duplicates("stock_id", keep="last")
        bw_idx = bw.set_index(bw["stock_id"].astype(str))
        df["per"] = bw_idx["PER"]
        df["pbr"] = bw_idx["PBR"]
        df["dividend_yield"] = bw_idx["dividend_yield"]

    t86_frames: list = results["t86"]
    if need_t86 and len(t86_frames) < t86_need_days:
        return ScreenOutcome("", 0, [])
    if t86_frames:
        foreign = [d.set_index(d["stock_id"].astype(str))["foreign_net"] for _, d in t86_frames]
        trust = [d.set_index(d["stock_id"].astype(str))["trust_net"] for _, d in t86_frames]
        span = min(query.t86_days, len(t86_frames))
        f_sum = _sum_frames(foreign[:span], df.index)
        t_sum = _sum_frames(trust[:span], df.index)
        df["foreign_net_lots"] = f_sum / 1000
        df["trust_net_lots"] = t_sum / 1000
        df["foreign_trust_gap_lots"] = (f_sum - t_sum).abs() / 1000
        if used & _STREAK_FACTORS:
            df["foreign_buy_streak"] = _streak(foreign, df.index)
            df["trust_buy_streak"] = _streak(trust, df.index)

    if need_qfiis:
        qfiis_frames: list = results["qfiis"]
        if len(qfiis_frames) < qfiis_need_days:
            return ScreenOutcome("", 0, [])
        latest = qfiis_frames[0][1].drop_duplicates("stock_id", keep="last")
        latest_idx = latest.set_index(latest["stock_id"].astype(str))
        df["foreign_ratio"] = latest_idx["foreign_ratio"]
        if "market_cap" in used:
            df["market_cap"] = latest_idx["shares_outstanding"] * df["close"] / 1e8
        if "foreign_ratio_delta" in used:
            prev = qfiis_frames[1][1].drop_duplicates("stock_id", keep="last")
            prev_ratio = prev.set_index(prev["stock_id"].astype(str))["foreign_ratio"]
            df["foreign_ratio_delta"] = df["foreign_ratio"] - prev_ratio.reindex(df.index)

    # 快照層過濾
    snapshot_conds = [c for c in query.filters if FACTORS[c.factor].layer == "snapshot"]
    deep_conds = [c for c in query.filters if FACTORS[c.factor].layer == "deep"]
    sort_is_deep = FACTORS[query.sort_factor].layer == "deep"

    for cond in snapshot_conds:
        df = df[_apply(df[cond.factor], cond)]
    if df.empty:
        return ScreenOutcome(data_date, 0, [])

    # 深度層：先依快照排序取前 30 檔，逐檔算深度因子後再過濾
    deep_note = ""
    if deep_conds or sort_is_deep:
        if sort_is_deep:
            pre_sort, pre_asc = "volume_lots", False  # 深度排序 → 以今日成交量選前 30
        else:
            pre_sort, pre_asc = query.sort_factor, not query.sort_desc
        df = df.dropna(subset=[pre_sort]).sort_values(pre_sort, ascending=pre_asc)
        shortlist = df.head(MAX_DEEP_CHECK)
        deep_note = f"⚙️ 深度條件僅驗證初篩前 {MAX_DEEP_CHECK} 檔"

        deep_used = {c.factor for c in deep_conds} | ({query.sort_factor} if sort_is_deep else set())
        deep_values = await _compute_deep(list(shortlist.index), deep_used)
        df = shortlist.join(deep_values)
        for cond in deep_conds:
            df = df[_apply(df[cond.factor], cond)]
        if df.empty:
            return ScreenOutcome(data_date, 0, [], deep_note)

    # 最終排序與候選
    df = df.dropna(subset=[query.sort_factor])
    df = df.sort_values(query.sort_factor, ascending=not query.sort_desc)
    passed = len(df)
    top = df.head(MAX_CANDIDATES)

    # facts：DSL 引用到的因子實際數值 (排序因子在前)，
    # 再補固定基本盤 (價量 + 法人 + 估值)，讓 Gemini 決選理由有料可寫
    seen: set[str] = set()
    ordered = [
        f for f in [query.sort_factor, *(c.factor for c in query.filters)]
        if not (f in seen or seen.add(f))
    ]
    ordered += [
        f
        for f in (
            "close", "change_pct", "foreign_net_lots", "trust_net_lots",
            "per", "dividend_yield",
        )
        if f not in seen
    ]

    candidates: list[Candidate] = []
    for ticker, row in top.iterrows():
        name, industry_name = universe[str(ticker)]
        facts = [_fact(f, row[f]) for f in ordered if f in top.columns]
        candidates.append(Candidate(str(ticker), name, industry_name, facts))
    return ScreenOutcome(data_date, passed, candidates, deep_note)


def _sum_frames(frames: list[pd.Series], index: pd.Index) -> pd.Series:
    total = pd.Series(0.0, index=index)
    for s in frames:
        total += pd.to_numeric(s, errors="coerce").reindex(index).fillna(0)
    return total


def _streak(frames: list[pd.Series], index: pd.Index) -> pd.Series:
    """從最近一日往回數連續買超 (>0) 天數。frames 最新在前。"""
    streak = pd.Series(0, index=index, dtype=int)
    alive = pd.Series(True, index=index)
    for s in frames:
        positive = pd.to_numeric(s, errors="coerce").reindex(index).fillna(0) > 0
        alive &= positive
        streak += alive.astype(int)
    return streak


def _apply(series: pd.Series, cond: Condition) -> pd.Series:
    """單一條件的布林遮罩；NaN 一律視為不通過 (含 != 比較)。"""
    return OPS[cond.op](series, cond.value) & series.notna()


def _fact(factor: str, value) -> str:
    desc = FACTORS[factor].description
    if isinstance(value, (bool, np.bool_)):
        text = "是" if bool(value) else "否"
    elif isinstance(value, (int, float, np.integer, np.floating)):
        text = f"{float(value):,.2f}".rstrip("0").rstrip(".")
    else:
        text = str(value)
    return f"{desc}：{text}"


async def _compute_deep(tickers: list[str], factors: set[str]) -> pd.DataFrame:
    """對 shortlist 逐檔計算深度因子 (FinMind，併發閘門保護)。

    單檔失敗只捨棄該檔 (值為 NaN → 過濾/排序時自然出局)，不拖垮整批。
    """
    sem = asyncio.Semaphore(CONCURRENCY)
    need_price = bool({"ma_bullish", "volume_ratio_5d"} & factors)

    async def one(ticker: str) -> dict:
        row: dict = {"stock_id": ticker}
        async with sem:
            if need_price:
                price = await finmind.fetch_daily_price(ticker, days=120)
                if "ma_bullish" in factors:
                    row["ma_bullish"] = _ma_bullish(price)
                if "volume_ratio_5d" in factors:
                    row["volume_ratio_5d"] = _volume_ratio_5d(price)
            if "revenue_yoy" in factors:
                rev = await finmind.fetch_month_revenue(ticker, months=14)
                row["revenue_yoy"] = _latest_revenue_yoy(rev)
            if "eps_positive_quarters" in factors:
                fs = await finmind.fetch_financial_statements(ticker)
                eps = _quarterly_eps(fs)
                row["eps_positive_quarters"] = (
                    sum(1 for v in eps[-4:] if v > 0) if len(eps) >= 4 else None
                )
        return row

    results = await asyncio.gather(*(one(t) for t in tickers), return_exceptions=True)
    rows = [r for r in results if isinstance(r, dict)]
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("深度因子計算失敗，已跳過該檔：%s", r)
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).set_index("stock_id")


def _ma_bullish(price: pd.DataFrame) -> bool | None:
    if price.empty or "close" not in price.columns or len(price) < 60:
        return None
    closes = price.sort_values("date")["close"].astype(float)
    ma5 = indicators.moving_average(closes, 5).iloc[-1]
    ma20 = indicators.moving_average(closes, 20).iloc[-1]
    ma60 = indicators.moving_average(closes, 60).iloc[-1]
    if pd.isna(ma60):
        return None
    last = float(closes.iloc[-1])
    return bool(last > float(ma5) > float(ma20) > float(ma60))


def _volume_ratio_5d(price: pd.DataFrame) -> float | None:
    if price.empty or "volume" not in price.columns or len(price) < 6:
        return None
    vols = price.sort_values("date")["volume"].astype(float)
    avg5 = float(vols.iloc[-6:-1].mean())
    if avg5 <= 0:
        return None
    return float(vols.iloc[-1]) / avg5
