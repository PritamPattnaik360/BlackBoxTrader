"""
Daily long-only strategies built on the indicator library (app.services.quant_engine.indicators).

Each strategy returns the engine's signal convention: +1 = enter long (when flat), -1 = exit
(when long), 0 = do nothing. Signals are read at the close of bar t and filled at the open of
t+1 by the engine. Two optional class attributes hand risk rules to the engine's simulator:

  atr_stop_mult   ATR trailing stop distance (None = no stop)
  max_hold        exit after this many bars in the trade (None = no time stop)

All indicators are causal, so computing them over warm-up history before the test window
leaks nothing.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.services.backtester.strategy import BaseStrategy, RegimeAdaptiveStrategy
from app.services.quant_engine import indicator_signal
from app.services.quant_engine import indicators as ind


def _signals(index: pd.Index, buy: pd.Series, sell: pd.Series) -> pd.Series:
    out = pd.Series(0, index=index)
    out[sell.fillna(False).astype(bool)] = -1
    out[buy.fillna(False).astype(bool)] = 1      # a fresh entry wins over an exit on the same bar
    return out


class BuyAndHoldStrategy(BaseStrategy):
    """Benchmark: buy on the first bar, hold to the end. Every strategy has to beat this."""

    atr_stop_mult = None
    max_hold = None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        # "Be long" on every bar: the engine buys at the first open of the test window and never sells.
        return pd.Series(1, index=df.index)


class TrendADXSupertrendStrategy(BaseStrategy):
    """
    Trend following, only when there is a trend.

    Enter: Supertrend is up, ADX >= adx_min with +DI > -DI, and close > EMA(trend_period).
    Exit:  Supertrend flips down, or the ATR trailing stop.
    ADX keeps it out of sideways chop, where plain crossover systems bleed on whipsaws.
    """

    def __init__(self, adx_min: float = 20.0, trend_period: int = 200, st_period: int = 10,
                 st_mult: float = 3.0, atr_stop_mult: float = 3.5):
        self.adx_min, self.trend_period = adx_min, trend_period
        self.st_period, self.st_mult = st_period, st_mult
        self.atr_stop_mult = atr_stop_mult
        self.max_hold = None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        a = ind.adx(df)
        st = ind.supertrend(df, self.st_period, self.st_mult)["supertrend_dir"]
        trend_ok = df["close"] > ind.ema(df["close"], self.trend_period)
        buy = (st == 1) & (a["adx"] >= self.adx_min) & (a["plus_di"] > a["minus_di"]) & trend_ok
        sell = st == -1
        return _signals(df.index, buy, sell)


class DonchianBreakoutStrategy(BaseStrategy):
    """
    Turtle-style breakout with volume confirmation.

    Enter: close above the prior entry_period-day high, on relative volume >= rvol_min,
           with ADX rising (the breakout is starting a trend, not ending one).
    Exit:  close below the prior exit_period-day low, or a 2.5 ATR trailing stop.
    """

    def __init__(self, entry_period: int = 55, exit_period: int = 20, rvol_min: float = 1.2,
                 atr_stop_mult: float = 2.5):
        self.entry_period, self.exit_period, self.rvol_min = entry_period, exit_period, rvol_min
        self.atr_stop_mult = atr_stop_mult
        self.max_hold = None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        hi = ind.donchian(df, self.entry_period)["donchian_high"]
        lo = ind.donchian(df, self.exit_period)["donchian_low"]
        a = ind.adx(df)["adx"]
        rvol = ind.relative_volume(df)
        buy = (df["close"] > hi) & (rvol >= self.rvol_min) & (a > a.shift(5))
        sell = df["close"] < lo
        return _signals(df.index, buy, sell)


class RSI2ReversionStrategy(BaseStrategy):
    """
    Short-term mean reversion inside a long-term uptrend (Connors RSI(2)).

    Enter: close > SMA(200), RSI(2) < rsi_entry, and close below the lower Bollinger band
           or the money-flow index washed out (MFI < 30), i.e. a real flush, not a drift.
    Exit:  close above SMA(5), RSI(2) > rsi_exit, max_hold bars, or a 3 ATR stop.
    """

    def __init__(self, rsi_entry: float = 10.0, rsi_exit: float = 70.0, max_hold: int = 10,
                 atr_stop_mult: float = 3.0):
        self.rsi_entry, self.rsi_exit = rsi_entry, rsi_exit
        self.max_hold, self.atr_stop_mult = max_hold, atr_stop_mult

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        r2 = ind.rsi(c, 2)
        bb = ind.bollinger(c)
        flush = (c < bb["bb_lower"]) | (ind.mfi(df) < 30)
        buy = (c > ind.sma(c, 200)) & (r2 < self.rsi_entry) & flush
        sell = (c > ind.sma(c, 5)) | (r2 > self.rsi_exit)
        return _signals(df.index, buy, sell)


class MACDVolumeStrategy(BaseStrategy):
    """
    MACD momentum confirmed by volume.

    Enter: MACD histogram crosses above zero, Chaikin Money Flow > 0 (accumulation),
           OBV above its 20-day EMA, close > EMA(100), RSI(14) < 70 (not already stretched).
    Exit:  histogram crosses below zero while CMF < 0, or a 3 ATR trailing stop.
    """

    def __init__(self, trend_period: int = 100, rsi_max: float = 70.0, atr_stop_mult: float = 3.0):
        self.trend_period, self.rsi_max = trend_period, rsi_max
        self.atr_stop_mult = atr_stop_mult
        self.max_hold = None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        hist = ind.macd(c)["macd_hist"]
        cmf = ind.cmf(df)
        obv = ind.obv(df)
        cross_up = (hist > 0) & (hist.shift(1) <= 0)
        cross_dn = (hist < 0) & (hist.shift(1) >= 0)
        buy = (cross_up & (cmf > 0) & (obv > ind.ema(obv, 20))
               & (c > ind.ema(c, self.trend_period)) & (ind.rsi(c) < self.rsi_max))
        sell = cross_dn & (cmf < 0)
        return _signals(df.index, buy, sell)


class IndicatorEnsembleStrategy(BaseStrategy):
    """
    The live indicator factor (quant_engine.indicator_signal) traded on its own.

    Enter: factor score >= entry (trend + money flow + oscillators agree) and close > EMA(200).
    Exit:  score <= exit, or a 3 ATR trailing stop.
    This is how to judge whether the factor earns its weight in the live blend.
    """

    def __init__(self, entry: float = 0.30, exit: float = -0.10, trend_period: int = 200,
                 atr_stop_mult: float = 3.0):
        self.entry, self.exit, self.trend_period = entry, exit, trend_period
        self.atr_stop_mult = atr_stop_mult
        self.max_hold = None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        score = indicator_signal.score_frame(df)["score"]
        trend_ok = df["close"] > ind.ema(df["close"], self.trend_period)
        buy = (score >= self.entry) & trend_ok
        sell = score <= self.exit
        return _signals(df.index, buy, sell)


class RegimeIndicatorStrategy(RegimeAdaptiveStrategy):
    """
    The current regime_adaptive strategy with the live indicator factor as a filter.

    Takes regime_adaptive's entries only when the indicator score is at least `veto`
    (trend and money flow are not against the trade), and leaves early when the score
    falls to `exit_score` or below. Everything else (bias switching, its stops) is unchanged.
    Shows whether adding the factor to the live blend helps what the bot already does.
    """

    atr_stop_mult = None
    max_hold = None

    def __init__(self, veto: float = 0.0, exit_score: float = -0.25, **kwargs):
        super().__init__(**kwargs)
        self.veto, self.exit_score = veto, exit_score

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        base = super().generate_signals(df).reindex(df.index).fillna(0).astype(int).values
        score = indicator_signal.score_frame(df)["score"].values
        out = np.zeros(len(base), dtype=int)
        pos = False
        for i, s in enumerate(base):
            sc = score[i]
            if not pos:
                if s == 1 and not np.isnan(sc) and sc >= self.veto:
                    out[i], pos = 1, True
            elif s == -1 or (not np.isnan(sc) and sc <= self.exit_score):
                out[i], pos = -1, False
        return pd.Series(out, index=df.index)


INDICATOR_STRATEGIES = {
    "buy_and_hold": BuyAndHoldStrategy,
    "trend_adx_supertrend": TrendADXSupertrendStrategy,
    "donchian_breakout": DonchianBreakoutStrategy,
    "rsi2_reversion": RSI2ReversionStrategy,
    "macd_volume": MACDVolumeStrategy,
    "indicator_ensemble": IndicatorEnsembleStrategy,
    "regime_indicators": RegimeIndicatorStrategy,
}
