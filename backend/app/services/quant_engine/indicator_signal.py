"""
Indicator factor: one (-1, 1) score from the indicators the other daily factors don't use.

The existing factors read closes only (RSI / MACD / EMA in technical.py, 12-1 momentum,
Bollinger mean reversion, trend lines). This factor adds what highs, lows and volume tell us:

  trend      0.45   ADX-gated direction (+DI vs -DI) and the Supertrend side. A weak ADX
                    (no trend) shrinks the read instead of letting chop flip it back and forth.
  volume     0.35   Money flow: Chaikin Money Flow, Money Flow Index and the 10-bar OBV slope.
                    Buying pressure confirms a move; price rising on distribution does not.
  oscillator 0.20   Stochastic %K and CCI, read contrarian (oversold = positive). A dip in an
                    uptrend counts in full; an oversold read against the trend counts half.

Positive = bullish. ``score_frame`` scores every bar (used by the backtester's
``indicator_ensemble`` strategy), ``compute`` returns the last bar (used live by signal_combiner),
so the factor the bot trades is the one the backtest measures.
"""
from __future__ import annotations

import logging
import math

import numpy as np
import pandas as pd

from app.services.quant_engine import indicators as ind

logger = logging.getLogger(__name__)

MIN_REQUIRED = 60
WEIGHTS = {"trend": 0.45, "volume": 0.35, "oscillator": 0.20}


def score_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Columns: score, trend, volume, oscillator (each -1..1) plus the raw inputs, per bar."""
    close = df["close"]
    a = ind.adx(df)
    st = ind.supertrend(df)

    # Trend: direction from the DI spread and Supertrend, scaled by trend strength (ADX 10 → 0.2, 30+ → 1).
    strength = ((a["adx"] - 10) / 20).clip(0.2, 1.0)
    di_dir = np.tanh((a["plus_di"] - a["minus_di"]) / 10)
    trend = (0.5 * di_dir + 0.5 * st["supertrend_dir"]) * strength

    # Volume / money flow.
    cmf = ind.cmf(df)
    mfi = ind.mfi(df)
    obv = ind.obv(df)
    obv_slope = (obv - obv.shift(10)) / df["volume"].rolling(10).sum().replace(0, np.nan)
    volume = (np.tanh(cmf * 4) + (mfi - 50) / 50 + obv_slope.clip(-1, 1)) / 3

    # Oscillators, contrarian: oversold → positive.
    stoch = ind.stochastic(df)
    cci = ind.cci(df)
    osc = ((50 - stoch["stoch_k"]) / 50 + -np.tanh(cci / 150)) / 2
    against_trend = np.sign(osc) * np.sign(trend) < 0
    osc_eff = osc.where(~against_trend, osc * 0.5)

    score = (WEIGHTS["trend"] * trend + WEIGHTS["volume"] * volume + WEIGHTS["oscillator"] * osc_eff).clip(-1, 1)
    warm = np.arange(len(df)) < MIN_REQUIRED - 1
    score[warm] = np.nan
    return pd.DataFrame({
        "score": score, "trend": trend, "volume": volume, "oscillator": osc_eff,
        "adx": a["adx"], "plus_di": a["plus_di"], "minus_di": a["minus_di"],
        "supertrend_dir": st["supertrend_dir"], "cmf": cmf, "mfi": mfi,
        "stoch_k": stoch["stoch_k"], "cci": cci, "close": close,
    }, index=df.index)


def compute(df: pd.DataFrame) -> dict:
    """Latest bar's indicator factor. ``score`` is 0.0 when there isn't enough clean data."""
    empty = {"score": 0.0, "trend": 0.0, "volume": 0.0, "oscillator": 0.0,
             "adx": None, "supertrend_dir": 0, "cmf": None, "mfi": None, "stoch_k": None, "cci": None}
    try:
        need = {"high", "low", "close", "volume"}
        if df is None or df.empty or not need.issubset(df.columns):
            return empty
        df = df.dropna(subset=list(need))
        if len(df) < MIN_REQUIRED:
            return empty
        row = score_frame(df).iloc[-1]
        if not math.isfinite(row["score"]):
            return empty

        def r(x, nd=4):
            return round(float(x), nd) if x is not None and math.isfinite(float(x)) else None

        return {
            "score": r(row["score"]), "trend": r(row["trend"]), "volume": r(row["volume"]),
            "oscillator": r(row["oscillator"]), "adx": r(row["adx"], 2),
            "supertrend_dir": int(row["supertrend_dir"]), "cmf": r(row["cmf"]),
            "mfi": r(row["mfi"], 2), "stoch_k": r(row["stoch_k"], 2), "cci": r(row["cci"], 2),
        }
    except Exception as e:
        logger.debug(f"Indicator factor failed: {e}")
        return empty
