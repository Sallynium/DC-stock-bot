"""模組 H：夜間策略掃描「法人鎖碼·窒息量築底」執行引擎。

spec: docs/superpowers/specs/2026-07-12-night-scan-design.md
漏斗：TWSE T86 + TPEx 上櫃法人 5 日合併 → 連買初篩 (全市場、零 FinMind 消耗)
     → 依投信連買強度取前 DEEP_CAP 檔 → FinMind 逐檔深度驗證
     (月營收 YoY/MoM → MACD 綠柱收斂 / KD 低檔金叉 / 窒息量)。

所有策略門檻集中在下方常數區，策略作者驗收後可直接調整。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import pandas as pd

from services import finmind, indicators, tpex, twse

logger = logging.getLogger(__name__)

# ── 策略門檻 (可調參數) ─────────────────────────────────────────
TRUST_STREAK = 3        # 投信連買天數門檻
FOREIGN_STREAK = 2      # 外資連買天數門檻 (與投信為 OR)
MACD_SHRINK_DAYS = 2    # OSC 綠柱連續縮短天數
KD_CROSS_WINDOW = 3     # KD 金叉須發生在最近 N 個交易日內
KD_CEILING = 55.0       # 金叉當日 D 值上限 (「低檔或中軸附近」)
VOL_DRY_RATIO = 1.0     # 今日量 < 前 5 日均量 × 此比率
REV_YOY_MIN = 20.0      # 最新月營收年增率下限 (%)
REV_MOM_MIN = 0.0       # 最新月營收月增率下限 (%)

# ── 額度與併發 ──────────────────────────────────────────────────
STREAK_WINDOW = 5       # 法人日報回溯視窗 (交易日)
DEEP_CAP = 40           # 進入 FinMind 深度驗證的上限 (免費額度硬約束)
CONCURRENCY = 3         # 個股級查詢併發閘門，與 screener.py 一致


@dataclass
class NightCandidate:
    ticker: str
    name: str
    industry: str
    market: str  # "上市" | "上櫃"
    facts: list[str] = field(default_factory=list)


@dataclass
class NightScanResult:
    data_date: str            # 空字串 = 數據源異常 (呼叫端須區分於 0 檔通過)
    streak_passed: int = 0    # 連買初篩通過檔數
    deep_checked: int = 0     # 實際進入深度驗證檔數 (≤ DEEP_CAP)
    revenue_passed: int = 0   # 通過營收關檔數
    skipped_mismatch: int = 0  # FinMind 日期不一致而跳過的檔數
    candidates: list[NightCandidate] = field(default_factory=list)


# ── 純函式層 ────────────────────────────────────────────────────


def _merge_days(
    twse_days: list[tuple[str, pd.DataFrame]],
    tpex_days: list[tuple[str, pd.DataFrame]],
) -> list[tuple[str, pd.DataFrame]] | None:
    """逐日合併上市/上櫃法人日報；任何一天日期錯位回 None (呼叫端視為異常)。"""
    merged: list[tuple[str, pd.DataFrame]] = []
    for (d1, f1), (d2, f2) in zip(twse_days, tpex_days):
        if d1 != d2:
            logger.warning("上市/上櫃法人日報日期錯位：%s vs %s", d1, d2)
            return None
        merged.append((d1, pd.concat([f1, f2], ignore_index=True)))
    return merged


def _streak_table(
    days: list[tuple[str, pd.DataFrame]], index: pd.Index
) -> pd.DataFrame:
    """對每檔計算外資/投信連買天數與近 3 日投信買超合計。days 最新在前。"""
    def series_of(col: str) -> list[pd.Series]:
        out = []
        for _, f in days:
            f = f.drop_duplicates("stock_id", keep="last")
            out.append(f.set_index(f["stock_id"].astype(str))[col])
        return out

    foreign = series_of("foreign_net")
    trust = series_of("trust_net")

    def streak(frames: list[pd.Series]) -> pd.Series:
        run = pd.Series(0, index=index, dtype=int)
        alive = pd.Series(True, index=index)
        for s in frames:
            positive = pd.to_numeric(s, errors="coerce").reindex(index).fillna(0) > 0
            alive &= positive
            run += alive.astype(int)
        return run

    trust_3d = pd.Series(0.0, index=index)
    for s in trust[:3]:
        trust_3d += pd.to_numeric(s, errors="coerce").reindex(index).fillna(0)

    return pd.DataFrame(
        {
            "foreign_streak": streak(foreign),
            "trust_streak": streak(trust),
            "trust_net_3d": trust_3d,
        }
    )


def _revenue_ok(rev: pd.DataFrame) -> tuple[bool, float | None, float | None]:
    """最新月營收 YoY > REV_YOY_MIN 且 MoM > REV_MOM_MIN。回 (是否通過, yoy, mom)。"""
    if rev.empty or "revenue" not in rev.columns or len(rev) < 2:
        return False, None, None
    rev = rev.sort_values(["revenue_year", "revenue_month"]).reset_index(drop=True)
    last = rev.iloc[-1]
    same_month = rev[
        (rev["revenue_year"] == last["revenue_year"] - 1)
        & (rev["revenue_month"] == last["revenue_month"])
    ]
    if same_month.empty:
        return False, None, None
    yoy_base = float(same_month["revenue"].iloc[0])
    prev = float(rev.iloc[-2]["revenue"])
    if yoy_base <= 0 or prev <= 0:
        return False, None, None
    yoy = (float(last["revenue"]) / yoy_base - 1) * 100
    mom = (float(last["revenue"]) / prev - 1) * 100
    return bool(yoy > REV_YOY_MIN and mom > REV_MOM_MIN), yoy, mom


def _macd_shrinking(closes: pd.Series) -> bool:
    """OSC < 0 且綠柱連續 MACD_SHRINK_DAYS 日縮短 (往 0 收斂)。"""
    osc = indicators.macd_series(closes)["osc"]
    if len(osc) < MACD_SHRINK_DAYS + 1:
        return False
    tail = osc.iloc[-(MACD_SHRINK_DAYS + 1):]
    if not (tail < 0).all():
        return False
    return bool((tail.diff().iloc[1:] > 0).all())


def _kd_cross_ok(price: pd.DataFrame) -> bool:
    """最近 KD_CROSS_WINDOW 日內發生金叉、交叉日 D ≤ KD_CEILING，且今日 K > D。"""
    kd = indicators.kd_series(price)
    k, d = kd["k"], kd["d"]
    if len(kd) < KD_CROSS_WINDOW + 1:
        return False
    if not float(k.iloc[-1]) > float(d.iloc[-1]):
        return False
    for i in range(len(kd) - KD_CROSS_WINDOW, len(kd)):
        crossed = float(k.iloc[i - 1]) < float(d.iloc[i - 1]) and float(k.iloc[i]) > float(d.iloc[i])
        if crossed and float(d.iloc[i]) <= KD_CEILING:
            return True
    return False


def _volume_dry(vols: pd.Series) -> tuple[bool, float | None]:
    """今日量 < 前 5 日均量 × VOL_DRY_RATIO。回 (是否窒息量, 量比)。"""
    if len(vols) < 6:
        return False, None
    avg5 = float(vols.iloc[-6:-1].mean())
    if avg5 <= 0:
        return False, None
    ratio = float(vols.iloc[-1]) / avg5
    return bool(ratio < VOL_DRY_RATIO), ratio


def _technical_verdict(price: pd.DataFrame, data_date: str) -> tuple[str, dict]:
    """技術面三條件綜合判定。

    回傳 ("pass", facts值) / ("fail", {}) / ("mismatch", {})；
    mismatch = FinMind 最新日 ≠ 法人日報基準日，數據視窗會偏移，寧可跳過。
    """
    if price.empty or len(price) < 60 or "close" not in price.columns:
        return "fail", {}
    price = price.sort_values("date").reset_index(drop=True)
    if str(price["date"].iloc[-1]) != data_date:
        return "mismatch", {}
    closes = price["close"].astype(float)
    vols = price["volume"].astype(float)

    dry, vol_ratio = _volume_dry(vols)
    if not dry or not _macd_shrinking(closes) or not _kd_cross_ok(price):
        return "fail", {}

    kd = indicators.kd_series(price)
    osc = indicators.macd_series(closes)["osc"]
    return "pass", {
        "close": float(closes.iloc[-1]),
        "vol_ratio": float(vol_ratio),
        "k": float(kd["k"].iloc[-1]),
        "d": float(kd["d"].iloc[-1]),
        "osc": float(osc.iloc[-1]),
        "osc_prev": float(osc.iloc[-2]),
    }


# ── 漏斗執行 ────────────────────────────────────────────────────


async def execute() -> NightScanResult:
    """全市場掃描：連買初篩 → 前 DEEP_CAP 檔深度驗證 → 通過清單。"""
    # 股票池 (FinMind) 與上市/上櫃法人日報互相獨立，三者併發抓取
    universe, twse_days, tpex_days = await asyncio.gather(
        twse.get_universe(),
        twse.fetch_t86_days(need=STREAK_WINDOW),
        tpex.fetch_inst_days(need=STREAK_WINDOW),
    )
    if not universe or len(twse_days) < STREAK_WINDOW or len(tpex_days) < STREAK_WINDOW:
        return NightScanResult(data_date="")
    merged = _merge_days(twse_days, tpex_days)
    if merged is None:
        return NightScanResult(data_date="")
    data_date = merged[0][0]

    twse_ids = set(twse_days[0][1]["stock_id"].astype(str)) if not twse_days[0][1].empty else set()
    latest_ids = merged[0][1]["stock_id"].astype(str) if not merged[0][1].empty else pd.Series(dtype=str)
    ids = [s for s in dict.fromkeys(latest_ids) if s in universe]
    if not ids:
        return NightScanResult(data_date=data_date)
    index = pd.Index(ids)

    table = _streak_table(merged, index)
    hits = table[
        (table["trust_streak"] >= TRUST_STREAK)
        | (table["foreign_streak"] >= FOREIGN_STREAK)
    ].sort_values(["trust_streak", "trust_net_3d"], ascending=[False, False])
    streak_passed = len(hits)
    shortlist = hits.head(DEEP_CAP)

    sem = asyncio.Semaphore(CONCURRENCY)

    async def check(ticker: str, row: pd.Series) -> tuple[str, NightCandidate | None]:
        async with sem:
            rev = await finmind.fetch_month_revenue(ticker, months=14)
        ok, yoy, mom = _revenue_ok(rev)
        if not ok:
            return "rev", None
        async with sem:
            price = await finmind.fetch_daily_price(ticker, days=120)
        verdict, tech = _technical_verdict(price, data_date)
        if verdict != "pass":
            return verdict, None
        name, industry = universe[ticker]
        market = "上市" if ticker in twse_ids else "上櫃"
        facts = [
            f"收盤 {tech['close']:.2f}｜量為 5 日均量 {tech['vol_ratio']:.2f} 倍（窒息量）",
            (
                f"投信連買 {int(row['trust_streak'])} 天、外資連買 {int(row['foreign_streak'])} 天"
                f"（近 3 日投信買超 {row['trust_net_3d'] / 1000:+,.0f} 張）"
            ),
            (
                f"MACD 綠柱收斂 {tech['osc_prev']:.2f} → {tech['osc']:.2f}｜"
                f"K {tech['k']:.1f} / D {tech['d']:.1f}"
            ),
            f"月營收 YoY {yoy:+.1f}%、MoM {mom:+.1f}%",
        ]
        return "pass", NightCandidate(ticker, name, industry, market, facts)

    results = await asyncio.gather(
        *(check(str(t), row) for t, row in shortlist.iterrows()),
        return_exceptions=True,
    )

    candidates: list[NightCandidate] = []
    revenue_passed = 0
    mismatch = 0
    for r in results:
        if isinstance(r, BaseException):
            logger.warning("夜掃個股深度檢查失敗，已跳過該檔：%s", r)
            continue
        tag, cand = r
        if tag == "mismatch":
            mismatch += 1
            continue
        if tag in ("fail", "pass"):
            revenue_passed += 1
        if tag == "pass" and cand is not None:
            candidates.append(cand)

    deep_checked = len(shortlist)
    if deep_checked and mismatch == deep_checked:
        # FinMind 與法人日報基準日整批不一致 → 數據源異常，嚴禁包裝成零檔通過
        logger.warning("夜掃 %d 檔深度驗證全因日期不一致跳過，回報數據源異常", mismatch)
        return NightScanResult(data_date="")

    return NightScanResult(
        data_date=data_date,
        streak_passed=streak_passed,
        deep_checked=deep_checked,
        revenue_passed=revenue_passed,
        skipped_mismatch=mismatch,
        candidates=candidates,
    )
