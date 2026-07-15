import pandas as pd
import pytest

from services import indicators


def test_macd_series_matches_hand_computed_values():
    # 手算驗證 (fast=2 → α=2/3, slow=3 → α=1/2, signal=2 → α=2/3)：
    # ema2 = 10, 10.6667, 11.5556, 12.5185；ema3 = 10, 10.5, 11.25, 12.125
    # dif  = 0, 0.16667, 0.30556, 0.39352
    # macd = 0, 0.11111, 0.24074, 0.34259；osc = dif - macd
    closes = pd.Series([10.0, 11.0, 12.0, 13.0])
    out = indicators.macd_series(closes, fast=2, slow=3, signal=2)
    assert out["dif"].iloc[-1] == pytest.approx(0.39352, abs=1e-4)
    assert out["macd"].iloc[-1] == pytest.approx(0.34259, abs=1e-4)
    assert out["osc"].iloc[-1] == pytest.approx(0.05093, abs=1e-4)


def test_macd_series_zero_for_constant_prices():
    out = indicators.macd_series(pd.Series([100.0] * 40))
    assert (out["osc"].abs() < 1e-9).all()
    assert (out["dif"].abs() < 1e-9).all()


def test_macd_series_empty_input_returns_empty_frame():
    out = indicators.macd_series(pd.Series([], dtype=float))
    assert out.empty
    assert list(out.columns) == ["dif", "macd", "osc"]
