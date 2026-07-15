"""金融指標純數值計算模組。

依 PRD 開發指導原則：資料取得與數值計算完全分離，
本模組只吃 pandas 結構、不碰任何 API，確保算力精準與異常可捕獲。

公式 (PRD 模組 A)：
  MA_N = (Σ_{i=1..N} Price_i) / N
  RSV  = (Close - MinLow_9) / (MaxHigh_9 - MinLow_9) × 100
  K    = 2/3 × K_yesterday + 1/3 × RSV
  D    = 2/3 × D_yesterday + 1/3 × K_current
  MACD: DIF = EMA_12 - EMA_26；MACD = EMA_9(DIF)；OSC = DIF - MACD
"""
from __future__ import annotations

import pandas as pd


def moving_average(closes: pd.Series, period: int) -> pd.Series:
    """簡單移動平均線 MA_N。"""
    if period <= 0:
        raise ValueError(f"MA 週期必須為正整數，收到 {period}")
    return closes.rolling(window=period, min_periods=period).mean()


def kd_series(
    df: pd.DataFrame, period: int = 9, initial: float = 50.0
) -> pd.DataFrame:
    """計算整段日 K 序列的 K/D 值。

    df 必須包含 high / low / close 欄位，回傳附加 rsv / k / d 欄位的副本。
    """
    required = {"high", "low", "close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"KD 計算缺少欄位: {missing}")

    out = df.copy()
    low_min = out["low"].rolling(window=period, min_periods=1).min()
    high_max = out["high"].rolling(window=period, min_periods=1).max()
    span = (high_max - low_min).replace(0, pd.NA)  # 避免除以零 (一字線行情)
    out["rsv"] = ((out["close"] - low_min) / span * 100).fillna(initial)

    k_vals: list[float] = []
    d_vals: list[float] = []
    k_prev, d_prev = initial, initial
    for rsv in out["rsv"]:
        k_now = (2 / 3) * k_prev + (1 / 3) * float(rsv)
        d_now = (2 / 3) * d_prev + (1 / 3) * k_now
        k_vals.append(k_now)
        d_vals.append(d_now)
        k_prev, d_prev = k_now, d_now

    out["k"] = k_vals
    out["d"] = d_vals
    return out


def latest_kd(df: pd.DataFrame, period: int = 9) -> tuple[float, float]:
    """回傳最新一根的 (K, D)。"""
    kd = kd_series(df, period)
    return float(kd["k"].iloc[-1]), float(kd["d"].iloc[-1])


def is_kd_golden_cross(df: pd.DataFrame, period: int = 9) -> bool:
    """昨日 K < D 且今日 K > D → KD 黃金交叉。df 最後一列須為最新數據。"""
    if len(df) < 2:
        return False
    kd = kd_series(df, period)
    k_prev, d_prev = kd["k"].iloc[-2], kd["d"].iloc[-2]
    k_now, d_now = kd["k"].iloc[-1], kd["d"].iloc[-1]
    return bool(k_prev < d_prev and k_now > d_now)


def is_break_down_ma(
    intraday_closes: pd.Series, latest_price: float, period: int
) -> bool:
    """實時跌破均線判定 (PRD 模組 A)。

    以今日 5 分鐘 K 線序列計算 MA_N；
    若前一根 5 分 K 收盤價 > MA_N，且當前最新價 < MA_N → 跌破。
    """
    if len(intraday_closes) < period + 1:
        return False
    ma = moving_average(intraday_closes, period)
    ma_now = ma.iloc[-1]
    if pd.isna(ma_now):
        return False
    prev_close = float(intraday_closes.iloc[-2])
    return prev_close > float(ma_now) and latest_price < float(ma_now)


def ma_alignment_label(closes: pd.Series) -> str:
    """回傳 MA5 / MA20 / MA60 排列狀態的中文描述 (供日報使用)。"""
    ma5 = moving_average(closes, 5).iloc[-1]
    ma20 = moving_average(closes, 20).iloc[-1]
    ma60 = moving_average(closes, 60).iloc[-1]
    if pd.isna(ma5) or pd.isna(ma20) or pd.isna(ma60):
        return "數據不足"
    if ma5 > ma20 > ma60:
        return f"多頭排列 📈 (MA5 {ma5:.2f} > MA20 {ma20:.2f} > MA60 {ma60:.2f})"
    if ma5 < ma20 < ma60:
        return f"空頭排列 📉 (MA5 {ma5:.2f} < MA20 {ma20:.2f} < MA60 {ma60:.2f})"
    return f"均線糾結 (MA5 {ma5:.2f} / MA20 {ma20:.2f} / MA60 {ma60:.2f})"


def macd_series(
    closes: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> pd.DataFrame:
    """MACD 指標序列：DIF = EMA(fast) − EMA(slow)；MACD(訊號線) = DIF 的
    EMA(signal)；OSC(柱狀體) = DIF − MACD。OSC < 0 即「綠柱」。

    回傳含 dif / macd / osc 三欄的 DataFrame，索引與 closes 對齊。
    """
    if closes.empty:
        return pd.DataFrame(columns=["dif", "macd", "osc"])
    ema_fast = closes.ewm(span=fast, adjust=False).mean()
    ema_slow = closes.ewm(span=slow, adjust=False).mean()
    dif = ema_fast - ema_slow
    macd = dif.ewm(span=signal, adjust=False).mean()
    return pd.DataFrame({"dif": dif, "macd": macd, "osc": dif - macd})
