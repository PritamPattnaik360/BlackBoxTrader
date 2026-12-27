"""
Ten more portfolio strategies (docs/strategy_round_two.md), with the contract of portfolio_strategies.py:
a panel in, long-only target weights decided at each close out, using only data up to that close.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.services.backtester.portfolio_strategies import ASSET_CLASS_ETFS, STOCKS_2005, _cols, _zero
from app.services.backtester.walk_forward import (
    Candidate, hold_between_rebalances, month_end_mask, stateful_entries,
)

PARITY = ["SPY", "TLT", "IEF", "GLD", "DBC"]
RISKY = ["SPY", "EFA", "EEM", "VNQ", "DBC", "GLD"]


def _monthly(w: pd.DataFrame) -> pd.DataFrame:
    return hold_between_rebalances(w, month_end_mask(w.index))


def _top(panel, score: pd.DataFrame, k: int) -> pd.DataFrame:
    w = _zero(panel)
    pick = score.rank(axis=1, ascending=False, method="first") <= k
    w[score.columns] = pick.astype(float) / k
    return _monthly(w)


# ---------------------------------------------------------------- asset classes

def risk_parity(panel, vol_days: int = 60):
    c = panel["close"][_cols(panel, PARITY)]
    inv = 1 / c.pct_change(fill_method=None).rolling(vol_days, min_periods=vol_days).std()
    w = _zero(panel)
    w[c.columns] = inv.div(inv.sum(axis=1, min_count=1), axis=0).fillna(0.0)
    return _monthly(w)


def balanced_vol_target(panel, target_vol: float = 0.08, vol_days: int = 20):
    r = panel["close"][["SPY", "IEF"]].pct_change(fill_method=None)
    rv = (0.6 * r["SPY"] + 0.4 * r["IEF"]).rolling(vol_days, min_periods=vol_days).std() * np.sqrt(252)
    scale = (target_vol / rv).clip(upper=1.0).fillna(0.0)
    w = _zero(panel)
    w["SPY"], w["IEF"] = 0.6 * scale, 0.4 * scale
    week = pd.Series(w.index.dayofweek, index=w.index).diff().fillna(-1) < 0
    return hold_between_rebalances(w, week)


def _long_only_min_var(cov: np.ndarray) -> np.ndarray:
    """Lowest-variance weights >= 0: drop the most negative asset until none is left negative."""
    keep = np.arange(len(cov))
    while True:
        x = np.linalg.solve(cov[np.ix_(keep, keep)], np.ones(len(keep)))
        x /= x.sum()
        if (x >= 0).all():
            out = np.zeros(len(cov))
            out[keep] = x
            return out
        keep = np.delete(keep, x.argmin())


def min_variance(panel, cov_days: int = 120):
    c = panel["close"][_cols(panel, ASSET_CLASS_ETFS)]
    r = c.pct_change(fill_method=None)
    w = _zero(panel)
    ends = month_end_mask(c.index).values
    for i in np.flatnonzero(ends):
        window = r.iloc[max(0, i - cov_days + 1): i + 1].dropna(axis=1)
        if len(window) < cov_days or window.shape[1] < 2:
            continue
        w.loc[c.index[i], window.columns] = _long_only_min_var(np.cov(window.values.T))
    return _monthly(w)


def _momentum_13612(c: pd.DataFrame) -> pd.DataFrame:
    return sum(12 / m * (c / c.shift(21 * m) - 1) for m in (1, 3, 6, 12)) / 4


def canary_momentum(panel, top_k: int = 2):
    m = _momentum_13612(panel["close"])
    risky = m[_cols(panel, RISKY)]
    ready = m[["EEM", "IEF"]].notna().all(axis=1)
    bad = (m[["EEM", "IEF"]] < 0).sum(axis=1) / 2              # share of the canaries that turned negative
    w = _zero(panel)
    w[risky.columns] = (risky.rank(axis=1, ascending=False) <= top_k).astype(float).div(top_k).mul(1 - bad, axis=0)
    w["IEF"] = bad
    return _monthly(w.where(ready, 0.0))


def accelerating_momentum(panel, safe: str = "IEF"):
    c = panel["close"][["SPY", "EFA"]]
    m = sum(c / c.shift(21 * k) - 1 for k in (1, 3, 6)) / 3
    ready, best = m.notna().all(axis=1), m.max(axis=1)
    w = _zero(panel)
    w["SPY"] = (ready & (best > 0) & (m["SPY"] >= m["EFA"])).astype(float)
    w["EFA"] = (ready & (best > 0) & (m["SPY"] < m["EFA"])).astype(float)
    w[safe] = (ready & (best <= 0)).astype(float)
    return _monthly(w)


def sell_in_may(panel, safe: str = "IEF"):
    w = _zero(panel)
    winter = w.index.month.isin([10, 11, 12, 1, 2, 3])         # decided at the month end before Nov ... Apr
    w["SPY"], w[safe] = winter.astype(float), (~winter).astype(float)
    return _monthly(w)


def channel_breakout(panel, days: int = 100):
    c = panel["close"][_cols(panel, ASSET_CLASS_ETFS)]
    held = stateful_entries(c >= c.rolling(days, min_periods=days).max(),
                            c <= c.rolling(days // 2, min_periods=days // 2).min())
    w = _zero(panel)
    w[c.columns] = held / len(c.columns)
    return w


# ---------------------------------------------------------------- stocks

def residual_momentum(panel, top_k: int = 10):
    c = panel["close"][_cols(panel, STOCKS_2005)]
    r = c.pct_change(fill_method=None)
    mkt = r.mean(axis=1)
    n = 252
    var = mkt.rolling(n, min_periods=n).var()
    beta = r.rolling(n, min_periods=n).cov(mkt).div(var, axis=0)
    resid = r.sub(beta.mul(mkt, axis=0))
    window = resid.shift(21).rolling(n - 21, min_periods=n - 21)
    return _top(panel, window.mean() / window.std(), top_k)


def low_max(panel, top_k: int = 10):
    c = panel["close"][_cols(panel, STOCKS_2005)]
    r = c.pct_change(fill_method=None)
    best5 = r.rolling(21, min_periods=21).apply(lambda x: np.sort(x)[-5:].mean(), raw=True)
    return _top(panel, -best5, top_k)


def same_month(panel, years: int = 5, top_k: int = 10):
    """At a month end, rank by the mean return over the coming month's 21 sessions in each past year."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    past = [c.shift(252 * y - 21) / c.shift(252 * y) - 1 for y in range(1, years + 1)]
    return _top(panel, sum(past) / years, top_k)


ROUND_TWO = [
    Candidate("risk_parity", risk_parity, {"vol_days": [60, 120]}, "etf"),
    Candidate("balanced_vol_target", balanced_vol_target, {"target_vol": [0.06, 0.08, 0.10]}, "etf"),
    Candidate("min_variance", min_variance, {"cov_days": [60, 120]}, "etf"),
    Candidate("canary_momentum", canary_momentum, {"top_k": [2, 3]}, "etf"),
    Candidate("accelerating_momentum", accelerating_momentum, {"safe": ["IEF", "TLT"]}, "etf"),
    Candidate("sell_in_may", sell_in_may, {"safe": ["IEF", "TLT"]}, "etf"),
    Candidate("channel_breakout", channel_breakout, {"days": [50, 100, 200]}, "etf"),
    Candidate("residual_momentum", residual_momentum, {"top_k": [5, 10]}, "stocks"),
    Candidate("low_max", low_max, {"top_k": [5, 10]}, "stocks"),
    Candidate("same_month", same_month, {"years": [3, 5]}, "stocks"),
]
