"""
Walk-forward research harness for portfolio strategies.

Why this exists: a single backtest over the whole history lets you pick parameters (or whole
strategies) that happened to fit that history. Here every strategy has a small parameter grid,
and each calendar year is traded with the parameters that had the best Sharpe on the years
*before* it (an expanding window). Stitching those years together gives an out-of-sample
equity curve: no year is ever traded with settings chosen by looking at that year.

Conventions (no look-ahead):
  * a strategy returns target weights decided at the close of day t (rows = dates, cols = tickers,
    long-only, each row sums to <= 1; the rest is cash earning 0)
  * those weights are held from the open of t+1: the return earned is open[t+2] / open[t+1] - 1
  * every change in held weight pays `cost_bps` per side (commission + slippage)

Panels are dicts of DataFrames {"open", "high", "low", "close", "volume"} with the same index and
columns. Missing prices are NaN; a ticker can't be bought on a day with no open price.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Callable

import numpy as np
import pandas as pd

TRADING_DAYS = 252
Panel = dict[str, pd.DataFrame]
StrategyFn = Callable[..., pd.DataFrame]


# ----------------------------------------------------------------------------------------------
# simulation
# ----------------------------------------------------------------------------------------------

def open_to_open_returns(panel: Panel) -> pd.DataFrame:
    """R[t] = open[t+1] / open[t] - 1: the return of holding from the open of t to the open of t+1."""
    o = panel["open"]
    return (o.shift(-1) / o - 1).fillna(0.0)


def portfolio_returns(panel: Panel, weights: pd.DataFrame, cost_bps: float = 5.0) -> pd.DataFrame:
    """
    Daily net returns of target `weights` (decided at each close). Returns a frame with columns
    gross, cost, net and exposure, indexed by the day the position is held from (open of t).
    """
    w = weights.reindex(index=panel["open"].index, columns=panel["open"].columns).fillna(0.0)
    w = w.clip(lower=0.0)
    total = w.sum(axis=1)
    w = w.div(total.where(total > 1.0, 1.0), axis=0)           # never more than 100% invested
    held = w.shift(1).fillna(0.0)                               # decided at close t-1, held from open t
    held = held.where(panel["open"].notna(), 0.0)               # can't hold what has no price
    r = open_to_open_returns(panel)
    gross = (held * r).sum(axis=1)
    turnover = held.diff().abs().sum(axis=1)
    turnover.iloc[0] = held.iloc[0].abs().sum()
    cost = turnover * cost_bps / 10_000
    return pd.DataFrame({"gross": gross, "cost": cost, "net": gross - cost,
                         "exposure": held.sum(axis=1), "turnover": turnover})


def metrics(returns: pd.Series, exposure: pd.Series | None = None, turnover: pd.Series | None = None) -> dict:
    r = returns.dropna()
    if len(r) < 20:
        return {"cagr": np.nan, "vol": np.nan, "sharpe": np.nan, "max_dd": np.nan, "total": np.nan,
                "exposure": np.nan, "turnover": np.nan, "pos_years": np.nan, "years": 0.0}
    eq = (1 + r).cumprod()
    years = len(r) / TRADING_DAYS
    cagr = eq.iloc[-1] ** (1 / years) - 1 if eq.iloc[-1] > 0 else -1.0
    vol = r.std() * np.sqrt(TRADING_DAYS)
    sharpe = r.mean() / r.std() * np.sqrt(TRADING_DAYS) if r.std() > 0 else 0.0
    dd = (eq / eq.cummax() - 1).min()
    yearly = (1 + r).groupby(r.index.year).prod() - 1
    return {
        "cagr": float(cagr), "vol": float(vol), "sharpe": float(sharpe), "max_dd": float(dd),
        "total": float(eq.iloc[-1] - 1), "years": float(years),
        "exposure": float(exposure.loc[r.index].mean()) if exposure is not None else np.nan,
        "turnover": float(turnover.loc[r.index].sum() / years) if turnover is not None else np.nan,
        "pos_years": float((yearly > 0).mean()),
    }


# ----------------------------------------------------------------------------------------------
# walk-forward selection
# ----------------------------------------------------------------------------------------------

@dataclass
class Candidate:
    name: str
    fn: StrategyFn
    grid: dict[str, list]
    universe: str                      # key of the panel it trades
    family: str = ""
    note: str = ""

    def param_sets(self) -> list[dict]:
        keys = list(self.grid)
        return [dict(zip(keys, vals)) for vals in product(*(self.grid[k] for k in keys))] or [{}]


@dataclass
class WalkForwardResult:
    name: str
    oos: pd.DataFrame                  # stitched out-of-sample daily frame (net, exposure, turnover)
    chosen: dict[int, dict]            # year -> params used that year
    per_param_oos: dict[str, float] = field(default_factory=dict)   # params -> CAGR over the OOS span
    per_param_full: dict[str, pd.DataFrame] = field(default_factory=dict)


def _key(p: dict) -> str:
    return ",".join(f"{k}={v}" for k, v in p.items()) or "default"


def walk_forward(panel: Panel, cand: Candidate, first_oos_year: int, last_year: int,
                 cost_bps: float = 5.0, min_train_years: int = 3, train_start: str | None = None,
                 fixed_choices: dict[int, dict] | None = None) -> WalkForwardResult:
    """
    For each year Y in [first_oos_year, last_year]: score every parameter set on [train_start, Y-1]
    by Sharpe of net returns, trade year Y with the best one. `fixed_choices` (year -> params) skips
    the pick and reuses earlier picks, e.g. to charge higher costs on the same trades. Strategies are causal, so computing
    each parameter set's returns once over the whole history and slicing is equivalent to rerunning
    them year by year (tests/unit/test_walk_forward.py checks this).
    """
    runs: dict[str, pd.DataFrame] = {}
    for p in cand.param_sets():
        runs[_key(p)] = portfolio_returns(panel, cand.fn(panel, **p), cost_bps)
    params = {_key(p): p for p in cand.param_sets()}

    idx = next(iter(runs.values())).index
    start = pd.Timestamp(train_start) if train_start else idx[0]
    pieces, chosen = [], {}
    for year in range(first_oos_year, last_year + 1):
        train = (idx >= start) & (idx < pd.Timestamp(f"{year}-01-01"))
        test = (idx >= pd.Timestamp(f"{year}-01-01")) & (idx < pd.Timestamp(f"{year + 1}-01-01"))
        if not test.any():
            continue
        if train.sum() < min_train_years * TRADING_DAYS * 0.9:
            continue
        if fixed_choices is not None:
            if year not in fixed_choices:
                continue
            chosen[year] = fixed_choices[year]
            pieces.append(runs[_key(fixed_choices[year])].loc[test])
            continue
        best, best_s = None, -np.inf
        for k, df in runs.items():
            r = df.loc[train, "net"]
            s = r.mean() / r.std() if r.std() > 0 else -np.inf
            if np.isfinite(s) and s > best_s:
                best, best_s = k, s
        if best is None:                     # nothing traded in the training years: keep the first setting
            best = next(iter(runs))
        chosen[year] = params[best]
        pieces.append(runs[best].loc[test])
    oos = pd.concat(pieces) if pieces else pd.DataFrame(columns=["net", "exposure", "turnover"])

    per_param = {}
    if len(oos):
        span = (idx >= oos.index[0]) & (idx <= oos.index[-1])
        for k, df in runs.items():
            per_param[k] = metrics(df.loc[span, "net"])["cagr"]
    return WalkForwardResult(cand.name, oos, chosen, per_param, runs)


# ----------------------------------------------------------------------------------------------
# small causal helpers shared by the strategies
# ----------------------------------------------------------------------------------------------

def sma(x: pd.DataFrame, n: int) -> pd.DataFrame:
    return x.rolling(n, min_periods=n).mean()


def rsi(close: pd.DataFrame, n: int) -> pd.DataFrame:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(dn > 0, 100.0).where(up.notna())


def month_end_mask(index: pd.DatetimeIndex) -> pd.Series:
    """True on the last trading day of each month in `index`."""
    s = pd.Series(index.month, index=index)
    return s.ne(s.shift(-1)).fillna(True)


def hold_between_rebalances(target: pd.DataFrame, rebalance: pd.Series) -> pd.DataFrame:
    """Keep the weights set on rebalance days until the next one (cash before the first)."""
    return target.where(rebalance, np.nan).ffill().fillna(0.0)


def stateful_entries(entry: pd.DataFrame, exit_: pd.DataFrame, max_hold: int | None = None) -> pd.DataFrame:
    """
    Per column, be in (1) from an entry signal until an exit signal or `max_hold` bars, else out (0).
    Pure function of past/current bars, evaluated at each close.
    """
    e, x = entry.fillna(False).values, exit_.fillna(False).values
    out = np.zeros(e.shape)
    for j in range(e.shape[1]):
        inpos, held = False, 0
        for i in range(e.shape[0]):
            if inpos:
                held += 1
                if x[i, j] or (max_hold and held >= max_hold):
                    inpos, held = False, 0
            elif e[i, j]:
                inpos, held = True, 0
            out[i, j] = 1.0 if inpos else 0.0
    return pd.DataFrame(out, index=entry.index, columns=entry.columns)
