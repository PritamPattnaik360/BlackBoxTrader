"""
Synthetic daily OHLCV for offline backtests and tests.

Prices switch between three hidden regimes (a Markov chain, ~60-bar average spells):
  bull   steady uptrend, low volatility
  bear   downtrend, high volatility
  chop   mean-reverting around a level, no drift

Volume rises with the size of the day's move but is the same on up and down days, so volume
indicators get no free edge from how the data was made. Results on this data test the code
and show how each strategy behaves in trends vs chop; they are not evidence about real markets.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

REGIMES = {
    #        daily drift, daily vol, pull back to level (0 = none)
    "bull": (0.0008, 0.011, 0.0),
    "bear": (-0.0010, 0.021, 0.0),
    "chop": (0.0, 0.014, 0.08),
}
STAY = 1 - 1 / 60          # chance of staying in the same regime each day


def make_ohlcv(n: int = 2520, seed: int = 0, start: str = "2015-01-02", price: float = 100.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    names = list(REGIMES)
    regime = rng.integers(len(names))
    logp, level = np.log(price), np.log(price)
    rows, regimes = [], []
    prev_close = price
    for _ in range(n):
        if rng.random() > STAY:
            regime = rng.integers(len(names))
            level = logp
        drift, vol, pull = REGIMES[names[regime]]
        ret = drift + vol * rng.standard_normal() + pull * (level - logp)
        gap = 0.25 * vol * rng.standard_normal()
        logp += ret
        close = float(np.exp(logp))
        open_ = prev_close * float(np.exp(gap))
        span = abs(rng.normal(0, vol * 0.6))
        high = max(open_, close) * (1 + span)
        low = min(open_, close) * (1 - abs(rng.normal(0, vol * 0.6)))
        volume = 1e6 * (1 + 25 * abs(ret)) * float(np.exp(0.3 * rng.standard_normal()))
        rows.append((open_, high, low, close, volume))
        regimes.append(names[regime])
        prev_close = close
    idx = pd.bdate_range(start, periods=n)
    df = pd.DataFrame(rows, index=idx, columns=["open", "high", "low", "close", "volume"])
    df["regime"] = regimes
    return df


def loader_for(universe: dict[str, pd.DataFrame]):
    """A run_backtest loader serving synthetic frames by ticker name."""
    def load(ticker: str, start: str, end: str) -> pd.DataFrame:
        df = universe[ticker]
        return df.loc[pd.Timestamp(start): pd.Timestamp(end)]
    return load
