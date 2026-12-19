"""
Build the three sleeves and the blend from market data (notebook cells 9-18 and 36, Experiment 7's R1 rules).

The backtest script and the live engine share this, so live decisions come from exactly the code that
produced the backtest numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

import numpy as np
import pandas as pd

from app.services.blend import core
from app.services.blend import params as P

NOISE, SPY_SLEEVE, MOMENTUM = "noise", "vol_spy", "momentum"
SLEEVE_NAMES = (NOISE, SPY_SLEEVE, MOMENTUM)


@dataclass
class MarketData:
    """Everything the sleeves are computed from.

    spy_dates may end with an unfinished decision day (its close NaN): live, the monthly weights are set
    during that session from data through the previous close. `next_session` is the session after the
    last date, so a final month-end can be recognised.
    """

    spy_dates: list[date]
    spy_close: np.ndarray  # all-adjusted
    grids: dict[str, core.MinuteGrid]
    stocks: core.StockData
    next_session: date | None = None

    @property
    def last_complete(self) -> int:
        """Index of the last session whose close is known."""
        finite = np.flatnonzero(np.isfinite(self.spy_close))
        return int(finite[-1])


@dataclass(frozen=True)
class Scenario:
    """One variant of the blend; the defaults are the adopted R1 rules (Experiment 7)."""

    cost_multiple: float = 1.0
    borrow: float = P.BORROW
    rate: float = 0.0
    delay: int = 0
    lag: int = P.BLEND_LAG
    window: int = P.BLEND_WINDOW
    lookback: int = P.LOOKBACK
    buckets: int = P.BUCKETS
    size: int = P.UNIVERSE_SIZE
    sleeves: tuple[str, ...] = SLEEVE_NAMES


@dataclass
class Sleeves:
    spy_dates: list[date]
    spy_return: np.ndarray
    month_end: np.ndarray
    last_complete: int
    vol_history_start: int
    vol_weights: dict[int, float]          # index in spy_dates -> SPY weight
    noise: pd.DataFrame                    # date-indexed: net, gross, turnover, orders, leverage, traded
    vol_spy: pd.DataFrame                  # date-indexed: net, gross, turnover, orders
    momentum_base: dict[int, np.ndarray]   # index in stocks.days -> unscaled beta-neutral targets
    momentum_targets: dict[int, np.ndarray]  # index in stocks.days -> scaled (6a) targets
    momentum_scales: dict[int, float]
    momentum: pd.DataFrame                 # date-indexed book: net, gross, turnover, orders
    blend: dict[str, core.BlendSleeve] = field(default_factory=dict)


def spy_returns(close: np.ndarray) -> np.ndarray:
    return np.concatenate([[np.nan], close[1:] / close[:-1] - 1])


def stock_spy_returns(stocks: core.StockData, dates: list[date], spy_return: np.ndarray) -> np.ndarray:
    """SPY's return on each stock session (raises if SPY is missing a session)."""
    spy_on = dict(zip(dates, spy_return))
    missing = [day for day in stocks.days if day not in spy_on]
    if missing:
        raise ValueError(f"SPY missing on {len(missing)} stock sessions, first {missing[0]}")
    return np.array([spy_on[day] for day in stocks.days])


def momentum_month_ends(stocks: core.StockData, next_session: date | None) -> list[int]:
    """Decision days in the stock data, counting the last day when the calendar shows it is a month-end."""
    last_is_month_end = next_session is not None and next_session.month != stocks.days[-1].month
    return core.month_end_days(stocks, include_last=last_is_month_end)


def build_sleeves(md: MarketData, s: Scenario = Scenario(), noise_frame: pd.DataFrame | None = None) -> Sleeves:
    """The three sleeves under one scenario (notebook `scenario_sleeves`)."""
    dates = md.spy_dates
    spy_return = spy_returns(md.spy_close)
    month_end = core.month_end_flags(dates, md.next_session)
    last = md.last_complete
    vol_start = next(i for i, day in enumerate(dates) if day >= date.fromisoformat(P.VOL_HISTORY_START))
    daily_interest = s.rate / P.TRADING_DAYS

    # Noise sleeve (half leverage). Its capital is cash overnight, so it earns the cash rate.
    if noise_frame is None:
        noise_params = replace(P.NOISE, cost_bps=P.NOISE.cost_bps * s.cost_multiple, borrow_rate=s.borrow)
        noise_frame = core.noise_sleeve(md.grids, noise_params)
    noise = noise_frame.copy()
    noise["net"] += daily_interest
    noise["gross"] += daily_interest

    # Vol-managed SPY.
    vol_weights = core.lagged_vol_weights(spy_return, month_end, s.lag, start=vol_start)
    spy_cost = P.ETF_COST * s.cost_multiple
    vol_spy = core.vol_spy_frame(dates, spy_return, month_end, vol_weights, last,
                                 cost=spy_cost, rate=s.rate, delay=s.delay)

    # Momentum 6a.
    stocks = md.stocks
    stock_spy = stock_spy_returns(stocks, dates, spy_return)
    stock_cost = P.STOCK_COST * s.cost_multiple
    options = {"cost": stock_cost, "borrow": s.borrow, "rate": s.rate, "delay": s.delay + P.MOMENTUM_DELAY}
    position = dates.index(stocks.days[-1])
    after_last_stock_day = dates[position + 1] if position + 1 < len(dates) else md.next_session
    base = {t: core.beta_neutral_targets(stocks, stock_spy, t, s.lookback, s.buckets, s.size)
            for t in momentum_month_ends(stocks, after_last_stock_day)}
    scaled, scales = core.vol_scaled(base, stocks, **options)
    book = core.run_book(scaled, stocks, **options)

    sleeves = Sleeves(dates, spy_return, month_end, last, vol_start, vol_weights, noise, vol_spy,
                      base, scaled, scales, book.frame())
    blend = {
        NOISE: core.BlendSleeve(core.by_date(noise[["net", "gross", "turnover", "orders"]]),
                                dict.fromkeys(dates, 0.0), 0.0),
        SPY_SLEEVE: core.BlendSleeve(
            core.by_date(vol_spy), core.exposure_after_close(
                {dates[i + s.delay]: w for i, w in vol_weights.items() if i + s.delay < len(dates)}, dates), spy_cost),
        MOMENTUM: core.BlendSleeve(
            core.by_date(sleeves.momentum), core.exposure_after_close(
                {stocks.days[t + s.delay + 1]: float(np.abs(w).sum()) for t, w in scaled.items()
                 if t + s.delay + 1 < len(stocks.days)}, dates), stock_cost),
    }
    sleeves.blend = {name: blend[name] for name in s.sleeves}
    return sleeves


def run_blend(sleeves: Sleeves, s: Scenario = Scenario()) -> tuple[pd.DataFrame, list[dict]]:
    """Daily net and gross blend returns and its rebalances (notebook `run_scenario`)."""
    first_rebalance = min(sleeves.vol_weights)
    return core.blend_frame(sleeves.blend, sleeves.spy_dates, sleeves.month_end, first_rebalance,
                            sleeves.last_complete, lag=s.lag, window=s.window, delay=s.delay)


def weights_at(sleeves: Sleeves, i: int, s: Scenario = Scenario()) -> dict[str, float] | None:
    """Blend weights decided at month-end index i (None if a sleeve lacks history)."""
    w = core.blend_weights(sleeves.blend, sleeves.spy_dates, i, s.lag, s.window)
    return None if w is None else dict(zip(sleeves.blend, map(float, w)))


def latest_month_end(sleeves: Sleeves, through: int | None = None) -> int:
    """The most recent month-end index at or before `through` (default: the last date)."""
    through = len(sleeves.spy_dates) - 1 if through is None else through
    ends = [int(i) for i in np.flatnonzero(sleeves.month_end) if i <= through]
    if not ends:
        raise ValueError("No month-end in the data")
    return ends[-1]
