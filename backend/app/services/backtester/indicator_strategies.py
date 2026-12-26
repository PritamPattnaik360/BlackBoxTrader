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


# ── Second batch: trend-continuation candidates (Dec 25) ─────────────────────

class TrendPullbackStrategy(BaseStrategy):
    """
    Buy the dip inside a strong uptrend.

    Enter: close > SMA(200), EMA(50) > SMA(200), ADX >= 20, and the stochastic %K turns back
           up through 20 (a short pullback ending), with close above EMA(50).
    Exit:  close below EMA(50), or a 3 ATR trailing stop.
    """

    def __init__(self, adx_min: float = 20.0, atr_stop_mult: float = 3.0):
        self.adx_min, self.atr_stop_mult, self.max_hold = adx_min, atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        sma200, ema50 = ind.sma(c, 200), ind.ema(c, 50)
        k = ind.stochastic(df)["stoch_k"]
        turn_up = (k > 20) & (k.shift(1) <= 20)
        buy = (c > sma200) & (ema50 > sma200) & (ind.adx(df)["adx"] >= self.adx_min) & turn_up & (c > ema50)
        sell = c < ema50
        return _signals(df.index, buy, sell)


class High52WeekStrategy(BaseStrategy):
    """
    52-week-high momentum: stocks making new highs tend to keep making them.

    Enter: close within 2% of the prior 252-day high, 6-month return > 0, close > SMA(200),
           and money flowing in (CMF > 0).
    Exit:  close below SMA(50), or a 3 ATR trailing stop.
    """

    def __init__(self, near: float = 0.98, atr_stop_mult: float = 3.0):
        self.near, self.atr_stop_mult, self.max_hold = near, atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        hi252 = df["high"].rolling(252, min_periods=252).max().shift(1)
        buy = (c >= self.near * hi252) & (ind.roc(c, 126) > 0) & (c > ind.sma(c, 200)) & (ind.cmf(df) > 0)
        sell = c < ind.sma(c, 50)
        return _signals(df.index, buy, sell)


class SqueezeBreakoutStrategy(BaseStrategy):
    """
    Volatility squeeze then expansion (Bollinger width at a 6-month low, then a break up).

    Enter: Bollinger width was in its lowest 20% of the last 126 days within the past 5 bars,
           close breaks above the upper band, CMF > 0 and close > SMA(200).
    Exit:  close below the middle band, or a 2.5 ATR trailing stop.
    """

    def __init__(self, atr_stop_mult: float = 2.5):
        self.atr_stop_mult, self.max_hold = atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        bb = ind.bollinger(c)
        w = bb["bb_width"]
        low_w = w <= w.rolling(126, min_periods=126).quantile(0.2)
        squeezed = low_w.astype(float).rolling(5, min_periods=1).max() > 0
        buy = squeezed & (c > bb["bb_upper"]) & (ind.cmf(df) > 0) & (c > ind.sma(c, 200))
        sell = c < bb["bb_mid"]
        return _signals(df.index, buy, sell)


class CalmTrendStrategy(BaseStrategy):
    """
    Hold long-term uptrends only while volatility is calm.

    Enter: EMA(50) > SMA(200), close > EMA(50), and ATR% (ATR / close) below its 1-year median.
    Exit:  close below SMA(200), EMA(50) < SMA(200), or ATR% above 1.5x its 1-year median,
           or a 4 ATR trailing stop.
    """

    def __init__(self, atr_stop_mult: float = 4.0):
        self.atr_stop_mult, self.max_hold = atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        ema50, sma200 = ind.ema(c, 50), ind.sma(c, 200)
        atr_pct = ind.atr(df) / c
        med = atr_pct.rolling(252, min_periods=252).median()
        buy = (ema50 > sma200) & (c > ema50) & (atr_pct < med)
        sell = (c < sma200) | (ema50 < sma200) | (atr_pct > 1.5 * med)
        return _signals(df.index, buy, sell)


class AbsoluteMomentumStrategy(BaseStrategy):
    """
    12-1 month time-series momentum, the classic trend premium.

    Enter: return from 12 months ago to 1 month ago > 0 and close > SMA(200).
    Exit:  that return below -2%, or close more than 3% under SMA(200) (bands cut churn),
           or a 4 ATR trailing stop.
    """

    def __init__(self, atr_stop_mult: float = 4.0):
        self.atr_stop_mult, self.max_hold = atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        mom = c.shift(21) / c.shift(252) - 1
        sma200 = ind.sma(c, 200)
        buy = (mom > 0) & (c > sma200)
        sell = (mom < -0.02) | (c < 0.97 * sma200)
        return _signals(df.index, buy, sell)


class KeltnerTrendStrategy(BaseStrategy):
    """
    Keltner channel breakout in a trending market.

    Enter: close above the upper Keltner band (EMA20 + 2 ATR) with ADX >= 25 and +DI > -DI.
    Exit:  close below the Keltner middle (EMA20), or a 3 ATR trailing stop.
    """

    def __init__(self, adx_min: float = 25.0, atr_stop_mult: float = 3.0):
        self.adx_min, self.atr_stop_mult, self.max_hold = adx_min, atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        kc = ind.keltner(df)
        a = ind.adx(df)
        buy = (c > kc["keltner_upper"]) & (a["adx"] >= self.adx_min) & (a["plus_di"] > a["minus_di"])
        sell = c < kc["keltner_mid"]
        return _signals(df.index, buy, sell)


class OBVBreakoutStrategy(BaseStrategy):
    """
    Volume leads price: OBV makes a new 50-day high while price is near its own.

    Enter: OBV above its prior 50-day high, close within 3% of the prior 50-day high,
           close > SMA(200).
    Exit:  close below EMA(20) while OBV is under its 20-day EMA, or a 3 ATR trailing stop.
    """

    def __init__(self, atr_stop_mult: float = 3.0):
        self.atr_stop_mult, self.max_hold = atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        c = df["close"]
        obv = ind.obv(df)
        obv_hi = obv.rolling(50, min_periods=50).max().shift(1)
        px_hi = df["high"].rolling(50, min_periods=50).max().shift(1)
        buy = (obv > obv_hi) & (c >= 0.97 * px_hi) & (c > ind.sma(c, 200))
        sell = (c < ind.ema(c, 20)) & (obv < ind.ema(obv, 20))
        return _signals(df.index, buy, sell)


INDICATOR_STRATEGIES = {
    "buy_and_hold": BuyAndHoldStrategy,
    "trend_adx_supertrend": TrendADXSupertrendStrategy,
    "donchian_breakout": DonchianBreakoutStrategy,
    "rsi2_reversion": RSI2ReversionStrategy,
    "macd_volume": MACDVolumeStrategy,
    "indicator_ensemble": IndicatorEnsembleStrategy,
    "regime_indicators": RegimeIndicatorStrategy,
    "trend_pullback": TrendPullbackStrategy,
    "high_52w": High52WeekStrategy,
    "squeeze_breakout": SqueezeBreakoutStrategy,
    "calm_trend": CalmTrendStrategy,
    "absolute_momentum": AbsoluteMomentumStrategy,
    "keltner_trend": KeltnerTrendStrategy,
    "obv_breakout": OBVBreakoutStrategy,
}

LIVE_SET = ("calm_trend", "obv_breakout", "absolute_momentum", "high_52w", "keltner_trend")


def held_mask(strategy, df: pd.DataFrame) -> pd.Series:
    """True on each bar's close where `strategy` (with its own stops) holds a position."""
    from app.services.backtester import engine
    sig = strategy.generate_signals(df).reindex(df.index).fillna(0)
    _, trades = engine._simulate_next_open(df, sig, 1_000_000.0, cost=0.0,
                                           atr_mult=getattr(strategy, "atr_stop_mult", None),
                                           max_hold=getattr(strategy, "max_hold", None))
    held = np.zeros(len(df), dtype=bool)
    for _, t in trades.iterrows():
        a, b = df.index.get_loc(t["entry_ts"]), df.index.get_loc(t["exit_ts"])
        held[a:(b + 1 if t["exit_reason"] == "end" else b)] = True
    return pd.Series(held, index=df.index)


class StrategyVoteStrategy(BaseStrategy):
    """
    The live strategies factor traded on its own: the five strategies in LIVE_SET vote.

    Enter: at least `min_long` of them hold a position. Exit: none of them do, or a 3 ATR stop.
    """

    def __init__(self, min_long: int = 2, atr_stop_mult: float = 3.0):
        self.min_long, self.atr_stop_mult, self.max_hold = min_long, atr_stop_mult, None

    def generate_signals(self, df: pd.DataFrame) -> pd.Series:
        count = sum(held_mask(INDICATOR_STRATEGIES[n](), df).astype(int) for n in LIVE_SET)
        return _signals(df.index, count >= self.min_long, count == 0)


INDICATOR_STRATEGIES["strategy_vote"] = StrategyVoteStrategy

