import math

import numpy as np
import pandas as pd
import pytest

from app.services.backtester import synthetic
from app.services.quant_engine import indicator_signal
from app.services.quant_engine import indicators as ind
from app.services.strategy import market_bias


def _bars(close, spread=0.01, volume=1e6):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2020-01-01", periods=len(close))
    return pd.DataFrame({"open": close, "high": close * (1 + spread), "low": close * (1 - spread),
                         "close": close, "volume": volume}, index=idx)


def test_rsi_extremes():
    up = pd.Series(np.arange(1.0, 60.0))
    assert ind.rsi(up).iloc[-1] == pytest.approx(100.0)
    assert ind.rsi(up[::-1].reset_index(drop=True)).iloc[-1] == pytest.approx(0.0)


def test_atr_equals_constant_range():
    df = _bars([100.0] * 60, spread=0.01)
    assert ind.atr(df).iloc[-1] == pytest.approx(2.0)


def test_trend_indicators_agree_on_a_steady_uptrend():
    df = _bars(100 * 1.004 ** np.arange(150))
    a = ind.adx(df).iloc[-1]
    assert a["plus_di"] > a["minus_di"] and a["adx"] > 25
    assert ind.supertrend(df)["supertrend_dir"].iloc[-1] == 1
    down = _bars(100 * 0.996 ** np.arange(150))
    assert ind.supertrend(down)["supertrend_dir"].iloc[-1] == -1


def test_volume_indicators_read_buying_pressure():
    df = _bars(100 * 1.004 ** np.arange(60))
    df["close"] = df["high"]                      # every bar closes on its high
    assert ind.cmf(df).iloc[-1] == pytest.approx(1.0)
    assert ind.mfi(df).iloc[-1] == pytest.approx(100.0)
    assert ind.obv(df).iloc[-1] > 0


def test_oscillators_and_bands():
    df = _bars(100 * 1.004 ** np.arange(60))
    df["close"] = df["high"]
    assert ind.stochastic(df)["stoch_k"].iloc[-1] == pytest.approx(100.0)
    assert ind.williams_r(df).iloc[-1] == pytest.approx(0.0)
    bb = ind.bollinger(df["close"])
    assert bb["bb_mid"].iloc[-1] == pytest.approx(df["close"].tail(20).mean())


def test_donchian_uses_prior_bars_only():
    df = _bars(np.arange(1.0, 40.0), spread=0.0)
    d = ind.donchian(df, 20)
    assert d["donchian_high"].iloc[-1] == df["high"].iloc[-2]
    assert (df["close"] > d["donchian_high"]).iloc[-1]   # a new high is a breakout


def test_features_are_causal():
    """No indicator may use future bars: values on a truncated history match the full run."""
    df = synthetic.make_ohlcv(n=400, seed=3).drop(columns="regime")
    full = ind.features(df)
    part = ind.features(df.iloc[:300])
    pd.testing.assert_frame_equal(full.iloc[:300], part, check_exact=False, rtol=1e-9, atol=1e-9)
    assert full.iloc[-1].notna().all()


def test_indicator_score_is_bounded_causal_and_bullish_in_an_uptrend():
    df = synthetic.make_ohlcv(n=400, seed=5).drop(columns="regime")
    sf = indicator_signal.score_frame(df)
    s = sf["score"].dropna()
    assert s.between(-1, 1).all() and sf["score"].iloc[: indicator_signal.MIN_REQUIRED - 1].isna().all()
    pd.testing.assert_series_equal(indicator_signal.score_frame(df.iloc[:250])["score"], sf["score"].iloc[:250])

    up = _bars(100 * 1.003 ** np.arange(120))
    up["close"] = up["high"] * 0.998
    assert indicator_signal.compute(up)["score"] > 0.3


def test_indicator_compute_handles_short_or_missing_data():
    assert indicator_signal.compute(None)["score"] == 0.0
    assert indicator_signal.compute(_bars([100.0] * 10))["score"] == 0.0
    assert indicator_signal.compute(_bars([100.0] * 80).drop(columns="volume"))["score"] == 0.0


def test_with_indicators_keeps_weights_summing_to_one():
    for p in market_bias.PROFILES.values():
        for w in (p.daily_weights, p.intraday_weights):
            out = market_bias.with_indicators(w, 0.12)
            assert math.isclose(sum(out.values()), 1.0, abs_tol=1e-9)
            assert out["indicators"] == 0.12
            assert market_bias.with_indicators(w, 0.0) == w
            both = market_bias.with_llm(out)
            assert math.isclose(sum(both.values()), 1.0, abs_tol=1e-9)
