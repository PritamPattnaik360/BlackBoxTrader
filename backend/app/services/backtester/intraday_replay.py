"""
Intraday replay: run a day-trade rule through real 5-minute bars and judge it on days it never saw.

Rules that keep the result honest:
  * entry is the open of the bar AFTER the signal's data ends, so a signal can't trade on its own bar
  * ATR comes from completed prior days only
  * if one bar touches both the stop and the target, the stop is assumed to have hit first
  * a gap through a stop fills at the worse open price, not at the stop
  * every trade pays costs on both sides
  * a rule is judged per trading day, because same-day trades move together and aren't independent

Change control: a new rule or weight has to pass `passes_gate` on HOLDOUT, which must stay untouched
while the rule is being designed. Pick and tune using DEVELOPMENT only.
"""
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

COST_PER_SIDE = 5e-4     # 5 bps a side: half the spread plus slippage on a liquid stock

DEVELOPMENT = (date(2022, 1, 3), date(2024, 12, 31))
HOLDOUT     = (date(2025, 1, 1), date(2026, 10, 8))
# The days the volatility lead was found on. Reported separately, never counted as evidence for it.
LEAD_WINDOW = (date(2026, 10, 9), date(2026, 11, 6))

GATE_MIN_T = 2.0
GATE_MIN_POSITIVE_YEARS = 0.6


@dataclass(frozen=True)
class Trade:
    ret: float        # net of costs, as a fraction of the position
    gross: float
    exit_idx: int
    reason: str       # stop | target | flatten


def simulate_trade(open_: np.ndarray, high: np.ndarray, low: np.ndarray, entry_idx: int, flatten_idx: int,
                   side: str = "long", stop_dist: float | None = None, target_dist: float | None = None,
                   cost_per_side: float = COST_PER_SIDE) -> Trade | None:
    """
    One same-day trade. Enters at open_[entry_idx] and exits at the first stop or target touched,
    otherwise at open_[flatten_idx] (the bot flattens at 15:50 ET). Distances are in price units.
    """
    if entry_idx >= flatten_idx or flatten_idx >= len(open_):
        return None
    entry = float(open_[entry_idx])
    if not np.isfinite(entry) or entry <= 0:
        return None
    sign = 1.0 if side == "long" else -1.0
    stop = entry - sign * stop_dist if stop_dist else None
    target = entry + sign * target_dist if target_dist else None

    exit_px, exit_idx, reason = float(open_[flatten_idx]), flatten_idx, "flatten"
    for j in range(entry_idx, flatten_idx):
        bar_open, bar_high, bar_low = float(open_[j]), float(high[j]), float(low[j])
        if stop is not None:
            if sign > 0 and bar_low <= stop:
                exit_px, exit_idx, reason = min(bar_open, stop), j, "stop"
                break
            if sign < 0 and bar_high >= stop:
                exit_px, exit_idx, reason = max(bar_open, stop), j, "stop"
                break
        if target is not None:
            if sign > 0 and bar_high >= target:
                exit_px, exit_idx, reason = max(bar_open, target), j, "target"
                break
            if sign < 0 and bar_low <= target:
                exit_px, exit_idx, reason = min(bar_open, target), j, "target"
                break
    gross = sign * (exit_px / entry - 1.0)
    return Trade(ret=gross - 2 * cost_per_side, gross=gross, exit_idx=exit_idx, reason=reason)


def in_period(index, period: tuple[date, date]) -> np.ndarray:
    days = np.array([d.date() if hasattr(d, "date") else d for d in index])
    return (days >= period[0]) & (days <= period[1])


def daily_stats(daily_returns: pd.Series) -> dict:
    """Summary of a per-trading-day return series (fractions). The t-stat is across days."""
    s = daily_returns.dropna()
    n = len(s)
    if n < 3:
        return {"days": n, "mean_bps": None, "t": None, "hit": None, "worst_pct": None, "best_pct": None}
    sd = float(s.std(ddof=1))
    return {
        "days": n,
        "mean_bps": round(float(s.mean()) * 1e4, 2),
        "t": round(float(s.mean()) / (sd / n ** 0.5), 2) if sd > 0 else None,
        "hit": round(float((s > 0).mean()), 3),
        "worst_pct": round(float(s.min()) * 100, 2),
        "best_pct": round(float(s.max()) * 100, 2),
    }


def yearly_means(daily_returns: pd.Series) -> dict[int, float]:
    s = daily_returns.dropna()
    years = pd.Series([d.year for d in s.index], index=s.index)
    return {int(y): round(float(v) * 1e4, 2) for y, v in s.groupby(years).mean().items()}


def passes_gate(candidate: pd.Series, baseline: pd.Series | None = None) -> tuple[bool, list[str]]:
    """
    The bar for changing the live bot. On HOLDOUT days the candidate must make money after costs,
    with t >= 2, in most calendar years. If a baseline is given, it must also beat it on a day-by-day
    paired comparison, counting days where the baseline didn't trade as 0.
    """
    held = candidate[in_period(candidate.index, HOLDOUT)].dropna()
    st = daily_stats(held)
    reasons = []
    if st["mean_bps"] is None:
        return False, [f"too few holdout days ({st['days']})"]
    if st["mean_bps"] <= 0:
        reasons.append(f"loses money on holdout ({st['mean_bps']:+.1f} bps/day)")
    if st["t"] is None or st["t"] < GATE_MIN_T:
        reasons.append(f"t {st['t']} is below {GATE_MIN_T}")
    years = yearly_means(held)
    share = sum(v > 0 for v in years.values()) / len(years)
    if share < GATE_MIN_POSITIVE_YEARS:
        reasons.append(f"positive in only {share:.0%} of years ({years})")
    if baseline is not None:
        base = baseline[in_period(baseline.index, HOLDOUT)]
        days = held.index.union(base.index)
        diff = held.reindex(days).fillna(0.0) - base.reindex(days).fillna(0.0)
        d = daily_stats(diff)
        if d["mean_bps"] is None or d["mean_bps"] <= 0 or d["t"] is None or d["t"] < GATE_MIN_T:
            reasons.append(f"doesn't clearly beat the current rules (diff {d['mean_bps']} bps/day, t {d['t']})")
    return not reasons, reasons or ["passes"]


def portfolio_day(trade_returns: np.ndarray, position_pct: float = 0.10, max_positions: int = 6) -> float:
    """Account return for one day: the first `max_positions` trades, each `position_pct` of equity."""
    taken = np.asarray(trade_returns, dtype=float)[:max_positions]
    return float(taken.sum() * position_pct)


def daily_metrics(df: pd.DataFrame, spy_ret_63: pd.Series) -> pd.DataFrame:
    """
    universe._metrics for every day at once, from a daily bar table with lowercase columns. Each row is
    what the screen knew at that day's CLOSE, so shift it one day before using it for the next session.
    """
    close, high, low, vol = df["close"], df["high"], df["low"], df["volume"]
    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(com=13, min_periods=14).mean()
    loss = (-delta).clip(lower=0).ewm(com=13, min_periods=14).mean()
    rs = gain / loss.clip(lower=1e-9)
    ma50 = close.rolling(50, min_periods=1).mean()
    ret_63 = close / close.shift(63) - 1
    m = pd.DataFrame({
        "price": close,
        "dollar_vol_m": (close * vol).rolling(20, min_periods=1).mean() / 1e6,
        "atr_pct": tr.rolling(14, min_periods=1).mean() / close,
        "ret_63d": ret_63.fillna(0.0),
        "rs_63d": ret_63.fillna(0.0) - spy_ret_63.reindex(close.index).fillna(0.0),
        "ret_5d": close / close.shift(5) - 1,
        "rsi": 100 - 100 / (1 + rs),
        "pct_from_high": close / high.rolling(252, min_periods=1).max() - 1,
        "above_ma50": close > ma50,
        "dist_ma50": close / ma50 - 1,
        "vol_surge": vol.rolling(3, min_periods=1).mean() / vol.rolling(50, min_periods=1).mean(),
        "bars": np.arange(1, len(close) + 1),
    })
    keep = (m["bars"] >= 70) & (m["price"] >= 5) & (m["dollar_vol_m"] >= 20)
    return m[keep].drop(columns="bars")
