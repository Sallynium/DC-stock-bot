"""模組 H：夜間策略掃描「小資族法人潛伏」評分引擎。

spec: docs/superpowers/specs/2026-07-12-night-scan-design.md

2026-08-13 改版：由「五關全過」硬門檻改為「護欄排除 + 100 分評分排名」。
舊版把「法人連買 + 高成長 + 窒息量 + MACD 綠柱 + KD 低檔金叉」五個條件
以 AND 疊起來，等於在找一個極罕見的狀態，實務上長期回報 0 檔。

漏斗：全市場行情快照 (上市+上櫃，零 FinMind 消耗)
        → 流動性/當日重挫護欄 → 法人偏多初篩 (正規化強度排序)
        → 前 DEEP_CAP 檔 FinMind 深度驗證 (營收 → 趨勢 → 技術三選二)
        → 100 分評分排名 → 達門檻者推薦、未達門檻者列為「接近標的」

兩個關鍵設計決定：

1. **排序改用「法人買超 ÷ 當日成交量」的相對強度。** 買超股數是絕對值，
   大型權值股成交量本就是中小型股的數十倍，絕對買超永遠霸榜；正規化後
   中小型股才有對等的競爭機會。這才是「一直推薦買不起的股票」的根因，
   硬砍股價上限只是遮住症狀。

2. **保留關注門檻，不做「每天硬湊 TOP N」。** 未達門檻時照實回報最高分
   標的並標示「未達關注門檻」，比包裝成推薦更誠實 —— 與 cogs/night_scan
   「數據源故障 ≠ 零檔通過」的既有原則一致。

所有策略門檻集中在下方常數區，策略作者驗收後可直接調整。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import pandas as pd

from services import finmind, indicators, tpex, twse

logger = logging.getLogger(__name__)

# ── 護欄 (全市場快照階段判定，零 FinMind 消耗) ──────────────────
MIN_TURNOVER = 30_000_000    # 當日成交金額下限 (元)；濾掉買得到卻賣不掉的冷門股
MAX_DAY_DROP_PCT = -5.0      # 當日跌幅低於此值直接排除 (接刀防護)

# ── 法人初篩 (0~6 分，達 INST_GATE 才進入 FinMind 深度驗證) ─────
# 舊版用「投信連 3 買 OR 外資連 2 買」的硬條件，但法人不需要連買才叫看好
# (ETF 調整、作帳、借券、ADR 換匯都會打斷連續性)，改判「是否偏多」。
INST_GATE = 2
W_INST_TRUST_5D = 2      # 投信近 5 日淨買超 > 0
W_INST_TRUST_3D = 2      # 投信近 3 日至少 2 日買超
W_INST_FOREIGN_5D = 1    # 外資近 5 日淨買超 > 0
W_INST_FOREIGN_3D = 1    # 外資近 3 日至少 2 日買超

# ── 基本面 ──────────────────────────────────────────────────────
REV_YOY_GATE = 10.0      # 營收年增率硬門檻 (舊版 20.0 過嚴)
REV_YOY_STRONG = 20.0    # 強成長加分線
# MoM 不再當淘汰條件：1~3 月受農曆春節影響普遍衰退，長期成長良好的公司
# 一樣會被誤殺；改為純加分項。

# ── 技術面 (三選二，不再要求全過) ──────────────────────────────
TECH_MIN_HITS = 2
VOL_DRY_LOW = 0.4        # 量縮區間下限；低於此為失量/無人接手，不是蓄勢
VOL_DRY_HIGH = 0.8       # 量縮區間上限；舊版 1.0 太寬，0.99 也算「窒息量」
KD_CROSS_WINDOW = 5      # 金叉回溯視窗 (顯示用；K > D 才是計分條件)

# ── 風險扣分 ────────────────────────────────────────────────────
MAX_20D_GAIN_PCT = 25.0  # 近 20 日漲幅超過此值扣分 (追高防護)

# ── 評分權重 (滿分 100) ─────────────────────────────────────────
W_REV_YOY_STRONG = 20.0
W_REV_YOY_PASS = 10.0
W_REV_MOM_STRONG = 5.0
W_REV_MOM_PASS = 2.5
W_TRUST_5D = 15.0
W_FOREIGN_5D = 10.0
W_TRUST_3D = 10.0
W_FOREIGN_3D = 5.0
W_ABOVE_MA20 = 10.0
W_MA20_OVER_MA60 = 10.0
W_MACD = 5.0
W_KD = 5.0
W_VOL_DRY = 5.0
P_OVERBOUGHT = -15.0

# ── 分級門檻 ────────────────────────────────────────────────────
SCORE_STRONG = 70.0   # 強烈關注
SCORE_GATE = 60.0     # 值得觀察 (達此分才列為當日標的)
NEAR_MISS_CAP = 3     # 未達門檻時列出的「接近標的」檔數

# ── 額度與併發 ──────────────────────────────────────────────────
STREAK_WINDOW = 5    # 法人日報回溯視窗 (交易日)
# FinMind 免費版 (帶 token) 為 600 requests/hour，每檔深度驗證 2 次呼叫；
# 舊版 40 檔僅用掉 80 次、剩餘額度全部閒置，是自我設限而非 API 限制。
DEEP_CAP = 100
CONCURRENCY = 3      # 個股級查詢併發閘門，與 screener.py 一致


@dataclass
class NightCandidate:
    ticker: str
    name: str
    industry: str
    market: str  # "上市" | "上櫃"
    score: float = 0.0
    close: float = 0.0
    facts: list[str] = field(default_factory=list)

    @property
    def tier(self) -> str:
        return "🔥 強烈關注" if self.score >= SCORE_STRONG else "⭐ 值得觀察"


@dataclass
class NightScanResult:
    data_date: str            # 空字串 = 數據源異常 (呼叫端須區分於 0 檔通過)
    liquid_passed: int = 0    # 通過流動性/重挫護欄檔數
    inst_passed: int = 0      # 法人偏多初篩通過檔數
    deep_checked: int = 0     # 實際進入深度驗證檔數 (≤ DEEP_CAP)
    revenue_passed: int = 0   # 通過營收關檔數
    skipped_mismatch: int = 0  # FinMind 日期不一致而跳過的檔數
    candidates: list[NightCandidate] = field(default_factory=list)
    near_misses: list[NightCandidate] = field(default_factory=list)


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


def _merge_quotes(twse_q: pd.DataFrame, tpex_q: pd.DataFrame) -> pd.DataFrame:
    """合併上市/上櫃行情快照，以 stock_id 為索引。"""
    frames = [f for f in (twse_q, tpex_q) if not f.empty]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df["stock_id"] = df["stock_id"].astype(str)
    df = df.drop_duplicates("stock_id", keep="first")
    return df.set_index("stock_id")


def _institutional_table(
    days: list[tuple[str, pd.DataFrame]], index: pd.Index
) -> pd.DataFrame:
    """法人籌碼表：連買天數 (顯示用) + 5 日淨買超與近 3 日買超天數 (評分用)。

    days 最新在前。
    """
    def series_of(col: str) -> list[pd.Series]:
        out = []
        for _, f in days:
            f = f.drop_duplicates("stock_id", keep="last")
            s = f.set_index(f["stock_id"].astype(str))[col]
            out.append(pd.to_numeric(s, errors="coerce").reindex(index).fillna(0))
        return out

    foreign = series_of("foreign_net")
    trust = series_of("trust_net")

    def streak(frames: list[pd.Series]) -> pd.Series:
        run = pd.Series(0, index=index, dtype=int)
        alive = pd.Series(True, index=index)
        for s in frames:
            alive &= s > 0
            run += alive.astype(int)
        return run

    def net_sum(frames: list[pd.Series]) -> pd.Series:
        total = pd.Series(0.0, index=index)
        for s in frames:
            total += s
        return total

    def buy_days(frames: list[pd.Series]) -> pd.Series:
        count = pd.Series(0, index=index, dtype=int)
        for s in frames:
            count += (s > 0).astype(int)
        return count

    table = pd.DataFrame(
        {
            "foreign_streak": streak(foreign),
            "trust_streak": streak(trust),
            "trust_5d": net_sum(trust),
            "foreign_5d": net_sum(foreign),
            "trust_days3": buy_days(trust[:3]),
            "foreign_days3": buy_days(foreign[:3]),
        }
    )
    table["inst_gate"] = (
        (table["trust_5d"] > 0) * W_INST_TRUST_5D
        + (table["trust_days3"] >= 2) * W_INST_TRUST_3D
        + (table["foreign_5d"] > 0) * W_INST_FOREIGN_5D
        + (table["foreign_days3"] >= 2) * W_INST_FOREIGN_3D
    )
    return table


def _revenue_ok(rev: pd.DataFrame) -> tuple[bool, float | None, float | None]:
    """最新月營收 YoY > REV_YOY_GATE。回 (是否通過, yoy, mom)。

    MoM 僅回傳供評分，不參與淘汰 (季節性產業會被誤殺)。
    """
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
    return bool(yoy > REV_YOY_GATE), yoy, mom


def _macd_improving(closes: pd.Series) -> tuple[bool, float, float]:
    """空方動能是否減弱：今日 OSC > 昨日 OSC。回 (是否改善, osc, osc_prev)。

    舊版要求 OSC < 0 且連 2 日收斂；但與新增的「站上 MA20」趨勢護欄互斥
    (站上月線的股票 OSC 多半已翻正)，兩者並存會讓命中率不升反降。
    """
    osc = indicators.macd_series(closes)["osc"]
    if len(osc) < 2:
        return False, 0.0, 0.0
    now, prev = float(osc.iloc[-1]), float(osc.iloc[-2])
    return now > prev, now, prev


def _kd_ok(price: pd.DataFrame) -> tuple[bool, bool, float, float]:
    """KD 是否偏多。回 (K > D, 近 KD_CROSS_WINDOW 日內是否金叉, k, d)。

    舊版另要求交叉日 D ≤ 55，會排除掉大量已轉強的標的，改為純顯示資訊。
    """
    kd = indicators.kd_series(price)
    k, d = kd["k"], kd["d"]
    if len(kd) < 2:
        return False, False, 0.0, 0.0
    crossed = False
    for i in range(max(1, len(kd) - KD_CROSS_WINDOW), len(kd)):
        if float(k.iloc[i - 1]) < float(d.iloc[i - 1]) and float(k.iloc[i]) > float(d.iloc[i]):
            crossed = True
            break
    k_now, d_now = float(k.iloc[-1]), float(d.iloc[-1])
    return k_now > d_now, crossed, k_now, d_now


def _volume_dry(vols: pd.Series) -> tuple[bool, float | None]:
    """量縮但不失量：今日量 / 前 5 日均量落在 [VOL_DRY_LOW, VOL_DRY_HIGH]。

    回 (是否符合, 量比)。舊版只要求 < 1.0，0.99 與 0.3 同等對待，
    但前者根本沒縮、後者是沒人要，兩種都不是「賣壓退潮」。
    """
    if len(vols) < 6:
        return False, None
    avg5 = float(vols.iloc[-6:-1].mean())
    if avg5 <= 0:
        return False, None
    ratio = float(vols.iloc[-1]) / avg5
    return bool(VOL_DRY_LOW <= ratio <= VOL_DRY_HIGH), ratio


def _technical_verdict(price: pd.DataFrame, data_date: str) -> tuple[str, dict]:
    """趨勢護欄 + 技術面三選二。

    回傳 ("pass", 指標值) / ("fail", {}) / ("mismatch", {})；
    mismatch = FinMind 最新日 ≠ 法人日報基準日，數據視窗會偏移，寧可跳過。
    """
    if price.empty or len(price) < 60 or "close" not in price.columns:
        return "fail", {}
    price = price.sort_values("date").reset_index(drop=True)
    if str(price["date"].iloc[-1]) != data_date:
        return "mismatch", {}
    closes = price["close"].astype(float)
    vols = price["volume"].astype(float)

    ma20 = indicators.moving_average(closes, 20).iloc[-1]
    ma60 = indicators.moving_average(closes, 60).iloc[-1]
    if pd.isna(ma20) or pd.isna(ma60):
        return "fail", {}
    ma20, ma60 = float(ma20), float(ma60)
    close = float(closes.iloc[-1])

    # 趨勢護欄：站不上月線的一律排除。舊策略「OSC 負值 + KD 低檔 + 量縮」
    # 本質上就是在描述一檔跌下來又沒人氣的股票，對新手極度危險 ——
    # 「還在下跌」與「打底完成」在指標上長得幾乎一樣，均線是唯一的分界。
    if close <= ma20:
        return "fail", {}

    dry, vol_ratio = _volume_dry(vols)
    macd_ok, osc, osc_prev = _macd_improving(closes)
    kd_ok, kd_crossed, k, d = _kd_ok(price)
    if sum([dry, macd_ok, kd_ok]) < TECH_MIN_HITS:
        return "fail", {}

    gain20 = (close / float(closes.iloc[-21]) - 1) * 100 if len(closes) >= 21 else 0.0

    return "pass", {
        "close": close,
        "ma20": ma20,
        "ma60": ma60,
        "vol_dry": dry,
        "vol_ratio": vol_ratio,
        "macd_ok": macd_ok,
        "osc": osc,
        "osc_prev": osc_prev,
        "kd_ok": kd_ok,
        "kd_crossed": kd_crossed,
        "k": k,
        "d": d,
        "gain20": gain20,
    }


def _score(row: pd.Series, yoy: float, mom: float, tech: dict) -> float:
    """100 分制綜合評分。權重為策略假設，尚未經回測驗證。"""
    score = 0.0
    # 基本面 (最高 25)
    score += W_REV_YOY_STRONG if yoy > REV_YOY_STRONG else W_REV_YOY_PASS
    if mom > 5.0:
        score += W_REV_MOM_STRONG
    elif mom > 0.0:
        score += W_REV_MOM_PASS
    # 法人籌碼 (最高 40)
    if row["trust_5d"] > 0:
        score += W_TRUST_5D
    if row["foreign_5d"] > 0:
        score += W_FOREIGN_5D
    if row["trust_days3"] >= 2:
        score += W_TRUST_3D
    if row["foreign_days3"] >= 2:
        score += W_FOREIGN_3D
    # 趨勢 (最高 20)；站上 MA20 已是硬門檻，能走到這裡必然成立
    score += W_ABOVE_MA20
    if tech["ma20"] > tech["ma60"]:
        score += W_MA20_OVER_MA60
    # 技術動能 (最高 15)
    if tech["macd_ok"]:
        score += W_MACD
    if tech["kd_ok"]:
        score += W_KD
    if tech["vol_dry"]:
        score += W_VOL_DRY
    # 風險扣分
    if tech["gain20"] > MAX_20D_GAIN_PCT:
        score += P_OVERBOUGHT
    return score


def _facts(row: pd.Series, yoy: float, mom: float, tech: dict) -> list[str]:
    """推播用的條列事實 (每則對應一個計分面向)。"""
    lot_cost = tech["close"] * 1000
    if tech["vol_ratio"] is None:
        vol_text = "量能資料不足"
    else:
        vol_text = f"量為 5 日均量 {tech['vol_ratio']:.2f} 倍"
        if tech["vol_dry"]:
            vol_text += "（量縮蓄勢）"
    trend = "多頭排列" if tech["ma20"] > tech["ma60"] else "月線之上、季線未過"
    kd_text = f"K {tech['k']:.1f} / D {tech['d']:.1f}"
    if tech["kd_crossed"]:
        kd_text += "（近期金叉）"
    facts = [
        f"收盤 {tech['close']:.2f}｜1 張約 NT${lot_cost:,.0f}（零股 100 股約 NT${lot_cost / 10:,.0f}）",
        f"月營收 YoY {yoy:+.1f}%、MoM {mom:+.1f}%",
        (
            f"投信 5 日買超 {row['trust_5d'] / 1000:+,.0f} 張"
            f"（近 3 日 {int(row['trust_days3'])} 日買超）｜"
            f"外資 5 日 {row['foreign_5d'] / 1000:+,.0f} 張"
        ),
        f"{trend}｜MA20 {tech['ma20']:.2f} / MA60 {tech['ma60']:.2f}",
        f"MACD {tech['osc_prev']:.2f} → {tech['osc']:.2f}｜{kd_text}｜{vol_text}",
    ]
    if tech["gain20"] > MAX_20D_GAIN_PCT:
        facts.append(f"⚠️ 近 20 日已漲 {tech['gain20']:+.1f}%，追高風險偏高（已扣分）")
    return facts


# ── 漏斗執行 ────────────────────────────────────────────────────


async def execute() -> NightScanResult:
    """全市場掃描：護欄 → 法人初篩 → 深度驗證 → 評分排名。"""
    # 股票池、上市/上櫃法人日報、上市/上櫃行情快照互相獨立，全部併發抓取
    universe, twse_days, tpex_days, twse_q, tpex_q = await asyncio.gather(
        twse.get_universe(),
        twse.fetch_t86_days(need=STREAK_WINDOW),
        tpex.fetch_inst_days(need=STREAK_WINDOW),
        twse.fetch_stock_day_all(),
        tpex.fetch_daily_quotes(),
    )
    if not universe or len(twse_days) < STREAK_WINDOW or len(tpex_days) < STREAK_WINDOW:
        return NightScanResult(data_date="")
    merged = _merge_days(twse_days, tpex_days)
    if merged is None:
        return NightScanResult(data_date="")
    data_date = merged[0][0]

    quotes = _merge_quotes(twse_q, tpex_q)
    if quotes.empty:
        logger.warning("夜掃：全市場行情快照為空，無法套用流動性護欄")
        return NightScanResult(data_date="")

    # 護欄：流動性不足 (賣不掉) 與當日重挫 (接刀) 一律排除。
    # 此階段全部來自 TWSE/TPEx 免費快照，零 FinMind 消耗。
    liquid = quotes[
        (quotes["turnover"] >= MIN_TURNOVER)
        & (quotes["change_pct"] > MAX_DAY_DROP_PCT)
    ]
    ids = [s for s in liquid.index if s in universe]
    if not ids:
        return NightScanResult(data_date=data_date)

    twse_ids = set(twse_days[0][1]["stock_id"].astype(str)) if not twse_days[0][1].empty else set()
    index = pd.Index(ids)
    table = _institutional_table(merged, index).join(
        liquid.loc[ids, ["close", "volume"]]
    )

    hits = table[table["inst_gate"] >= INST_GATE].copy()
    # 正規化：法人 5 日淨買超相當於幾個交易日的成交量。買超「股數」是絕對值，
    # 大型權值股必然勝出，除以成交量後中小型股才有對等的競爭機會。
    hits["inst_strength"] = (hits["trust_5d"] + hits["foreign_5d"]) / hits[
        "volume"
    ].replace(0, pd.NA)
    hits = hits.sort_values(
        ["inst_strength", "inst_gate"], ascending=[False, False]
    )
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
        return "pass", NightCandidate(
            ticker=ticker,
            name=name,
            industry=industry,
            market=market,
            score=_score(row, yoy, mom, tech),
            close=tech["close"],
            facts=_facts(row, yoy, mom, tech),
        )

    results = await asyncio.gather(
        *(check(str(t), row) for t, row in shortlist.iterrows()),
        return_exceptions=True,
    )

    scored: list[NightCandidate] = []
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
            scored.append(cand)

    deep_checked = len(shortlist)
    if deep_checked and mismatch == deep_checked:
        # FinMind 與法人日報基準日整批不一致 → 數據源異常，嚴禁包裝成零檔通過
        logger.warning("夜掃 %d 檔深度驗證全因日期不一致跳過，回報數據源異常", mismatch)
        return NightScanResult(data_date="")

    scored.sort(key=lambda c: c.score, reverse=True)
    return NightScanResult(
        data_date=data_date,
        liquid_passed=len(ids),
        inst_passed=len(hits),
        deep_checked=deep_checked,
        revenue_passed=revenue_passed,
        skipped_mismatch=mismatch,
        candidates=[c for c in scored if c.score >= SCORE_GATE],
        near_misses=[c for c in scored if c.score < SCORE_GATE][:NEAR_MISS_CAP],
    )
