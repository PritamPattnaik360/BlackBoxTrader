"""
Pure math of the risk-managed three-sleeve blend.

Ported from the research notebook notebooks/risk_managed_blend.ipynb (Experiments 6 and 7) with the same rules and
parameters. The notebook's function names are kept so the two can be read side by side; polars frames
became pandas/numpy. Nothing here touches the network or the broker.

Day arguments are positions in the date lists passed in. Every function uses only data up to the day
it is given, so the same code serves the backtest and the live decisions.
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from app.services.blend import params as P

# --------------------------------------------------------------------------------------------------
# Noise sleeve: intraday noise-area breakout on SPY and QQQ, flat by the close
# --------------------------------------------------------------------------------------------------


@dataclass
class MinuteGrid:
    """One symbol's sessions as day x minute-of-session arrays (NaN where a minute is missing)."""

    symbol: str
    days: list[date]
    session_minutes: np.ndarray  # 390 on full days, 210 on half days
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    adjusted_close: np.ndarray  # daily all-adjusted close, for volatility only
    official_close: np.ndarray  # closing-auction price, for the end-of-day exit only

    def last_minute(self, day: int) -> int:
        """Index of the session's final minute that has a close."""
        return int(np.flatnonzero(np.isfinite(self.close[day]))[-1])


def day_inputs(grid: MinuteGrid, day: int, p: P.NoiseParams = P.NOISE) -> dict | None:
    """Bands, VWAP and leverage for one session from information available that day (None if not enough history)."""
    warmup = max(p.band_days, p.vol_days + 1)
    day_open = grid.open[day, 0]
    if day < warmup or not np.isfinite(day_open):
        return None
    opens = grid.open[day - p.band_days:day, 0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # minutes after a half day's close are all NaN
        # Average distance from the open at each minute over the prior sessions only.
        sigma = np.nanmean(np.abs(grid.close[day - p.band_days:day] / opens[:, None] - 1), axis=0)
    prior_close = grid.close[day - 1, grid.last_minute(day - 1)]
    upper = max(day_open, prior_close) * (1 + sigma)
    lower = min(day_open, prior_close) * (1 - sigma)
    typical = (grid.high[day] + grid.low[day] + grid.close[day]) / 3
    volume = np.nan_to_num(grid.volume[day])
    vwap = np.cumsum(np.nan_to_num(typical) * volume) / np.maximum(np.cumsum(volume), 1)
    # Volatility of the prior vol_days adjusted close-to-close returns.
    closes = grid.adjusted_close[day - p.vol_days - 1:day]
    volatility = np.std(closes[1:] / closes[:-1] - 1, ddof=1)
    leverage = min(p.max_leverage, p.target_vol / volatility)
    return {"open": float(day_open), "upper": upper, "lower": lower, "vwap": vwap, "leverage": float(leverage)}


def decide(position: int, price: float, upper: float, lower: float, vwap: float) -> int:
    """Target position (-1, 0, 1) at one decision time."""
    if position == 1 and price < max(upper, vwap):
        position = 0
    if position == -1 and price > min(lower, vwap):
        position = 0
    if position == 0:
        position = 1 if price > upper else -1 if price < lower else 0
    return position


def decision_minutes(last_minute: int, check_every: int = P.NOISE.check_every) -> list[int]:
    """Minute-of-session indices whose close triggers a decision (fills at the next minute's open)."""
    return list(range(check_every - 1, last_minute, check_every))


def fill_cost(shares: int, price: float, p: P.NoiseParams) -> float:
    """Dollar cost of one fill: bps of notional."""
    return shares * price * p.cost_bps / 1e4


def trade_day(grid: MinuteGrid, day: int, p: P.NoiseParams, equity: float) -> dict:
    """Simulate one session; dollar P&L before and after costs, notional traded, orders and the trade list."""
    result = {"gross": 0.0, "net": 0.0, "notional": 0.0, "orders": 0, "leverage": 0.0, "trades": []}
    inputs = day_inputs(grid, day, p)
    if inputs is None:
        return result
    shares = int(equity * inputs["leverage"] / inputs["open"])
    result["leverage"] = inputs["leverage"]
    if shares == 0:
        return result
    last = grid.last_minute(day)
    position, entry = 0, None

    def close_position(minute: int, price: float, reason: str) -> None:
        exit_cost = fill_cost(shares, price, p)
        gross = position * (price - entry["price"]) * shares
        result["trades"].append({"date": grid.days[day], "side": position, "shares": shares,
                                 "entry_minute": entry["minute"], "entry": entry["price"], "exit_minute": minute,
                                 "exit": price, "exit_reason": reason, "gross": gross,
                                 "costs": entry["cost"] + exit_cost})
        result["notional"] += shares * price

    for minute in decision_minutes(last, p.check_every):
        price, fill = grid.close[day, minute], grid.open[day, minute + 1]
        if not (np.isfinite(price) and np.isfinite(fill)):
            continue
        target = decide(position, price, inputs["upper"][minute], inputs["lower"][minute], inputs["vwap"][minute])
        if target == position:
            continue
        result["orders"] += 1  # an exit, an entry, or a reversal is one order
        if position != 0:
            close_position(minute + 1, fill, "reverse" if target != 0 else "stop")
        if target != 0:
            entry = {"minute": minute + 1, "price": fill, "cost": fill_cost(shares, fill, p)}
            result["notional"] += shares * fill
        position = target
    if position != 0:
        # Market-on-close order sent after the last decision; fills at the closing auction.
        exit_price = grid.official_close[day] if p.official_close_exit else grid.close[day, last]
        close_position(last + 1, exit_price, "close")
        result["orders"] += 1
    borrow = 0.0
    if any(trade["side"] == -1 for trade in result["trades"]):
        borrow = p.borrow_rate / P.TRADING_DAYS * shares * inputs["open"]
    result["gross"] = sum(trade["gross"] for trade in result["trades"])
    result["net"] = result["gross"] - sum(trade["costs"] for trade in result["trades"]) - borrow
    return result


def run_noise_leg(grid: MinuteGrid, p: P.NoiseParams = P.NOISE,
                  starting_equity: float = P.STARTING_EQUITY) -> tuple[list[dict], pd.DataFrame]:
    """Every session in order, sized from the previous close's net equity. Returns (trades, daily curve)."""
    equity = starting_equity
    trades, curve = [], []
    for day in range(len(grid.days)):
        result = trade_day(grid, day, p, equity)
        trades.extend(result["trades"])
        curve.append({"date": grid.days[day], "equity_before": equity,
                      "gross": result["gross"] / equity, "net": result["net"] / equity,
                      "turnover": result["notional"] / equity, "orders": result["orders"],
                      "leverage": result["leverage"], "traded": bool(result["trades"])})
        equity += result["net"]
    return trades, pd.DataFrame(curve)


def noise_sleeve(grids: dict[str, MinuteGrid], p: P.NoiseParams = P.NOISE) -> pd.DataFrame:
    """Daily sleeve returns per $1 of sleeve, indexed by date: average of the legs; orders summed."""
    legs = []
    for symbol, grid in grids.items():
        _, curve = run_noise_leg(grid, p)
        legs.append(curve.set_index("date")[["gross", "net", "turnover", "orders", "leverage", "traded"]])
    joined = pd.concat(legs, axis=1, keys=list(grids), join="inner")
    frame = pd.DataFrame({
        "gross": joined.xs("gross", axis=1, level=1).mean(axis=1),
        "net": joined.xs("net", axis=1, level=1).mean(axis=1),
        "turnover": joined.xs("turnover", axis=1, level=1).mean(axis=1),
        "orders": joined.xs("orders", axis=1, level=1).sum(axis=1).astype(int),
        "leverage": joined.xs("leverage", axis=1, level=1).mean(axis=1),
        "traded": joined.xs("traded", axis=1, level=1).any(axis=1),
    })
    frame.index.name = "date"
    return frame


# --------------------------------------------------------------------------------------------------
# Vol-managed SPY: hold min(1.5, c / RV21) x capital in SPY, reset at each month-end
# --------------------------------------------------------------------------------------------------


def month_end_flags(dates: list[date], next_session: date | None = None) -> np.ndarray:
    """True on the last session of each month. The final date counts only if `next_session` shows it."""
    flags = [dates[i + 1].month != dates[i].month for i in range(len(dates) - 1)]
    flags.append(next_session is not None and next_session.month != dates[-1].month)
    return np.array(flags, dtype=bool)


def lagged_vol_weights(spy_return: np.ndarray, month_end: np.ndarray, lag: int = P.VOL_LAG,
                       start: int = 0) -> dict[int, float]:
    """SPY weight min(1.5, c / RV21) at each month-end i, from SPY returns through close i - lag.

    RV21 is the mean squared daily return over 21 sessions; c is the mean of every RV21 so far (12 needed).
    `start` is the first session the history may use.
    """
    weights, history = {}, []
    for i in np.flatnonzero(month_end):
        end = i - lag
        if end - start < P.RV_DAYS:
            continue  # needs 21 daily returns (22 closes)
        rv = np.mean(spy_return[end - P.RV_DAYS + 1:end + 1] ** 2)
        history.append(rv)
        if len(history) >= P.RV_MIN_HISTORY:
            weights[int(i)] = min(P.VOL_CAP, np.mean(history) / rv)
    return weights


def vol_spy_sleeve(dates: list[date], spy_return: np.ndarray, month_end: np.ndarray, weights: dict[int, float],
                   last_index: int, with_costs: bool, cost: float = P.ETF_COST, rate: float = 0.0,
                   delay: int = 0, first_rebalance: int | None = None) -> pd.DataFrame:
    """Daily per-$ returns of w x SPY plus cash (the SPY sleeve alone), from the first weight to last_index.

    The weight decided at month-end close m is traded at close m + delay. Cash earns `rate` per year.
    `cost` is per side on SPY notional.
    """
    first = min(weights) if first_rebalance is None else first_rebalance
    spy_value = weights[first]
    cash = 1.0 - spy_value - (cost * spy_value if with_costs else 0.0)
    equity_before, rows = 1.0, []
    for i in range(first + 1, last_index + 1):
        spy_value *= 1 + spy_return[i]
        cash *= 1 + rate / P.TRADING_DAYS
        traded, orders = 0.0, 0
        decided = i - delay
        if month_end[decided] and decided > first and i < last_index:
            equity = spy_value + cash
            target = weights[decided] * equity
            traded, orders = abs(target - spy_value), 1
            cash = equity - target - (cost * traded if with_costs else 0.0)
            spy_value = target
        if i == first + 1:
            traded, orders = traded + weights[first], orders + 1  # opening purchase
        equity = spy_value + cash
        rows.append({"date": dates[i], "return": equity / equity_before - 1, "turnover": traded / equity_before,
                     "orders": orders})
        equity_before = equity
    return pd.DataFrame(rows)


def vol_spy_frame(dates, spy_return, month_end, weights, last_index, **options) -> pd.DataFrame:
    """The SPY sleeve's net and gross returns side by side, indexed by date."""
    net = vol_spy_sleeve(dates, spy_return, month_end, weights, last_index, True, **options)
    gross = vol_spy_sleeve(dates, spy_return, month_end, weights, last_index, False, **options)
    frame = net.rename(columns={"return": "net"}).set_index("date")
    frame["gross"] = gross["return"].to_numpy()
    return frame


# --------------------------------------------------------------------------------------------------
# Momentum 6a: beta-neutral, vol-scaled 12-1 momentum, long the top decile, short the bottom
# --------------------------------------------------------------------------------------------------


@dataclass
class StockData:
    """Day x symbol matrices for common stocks (NaN where a stock has no bar); columns in symbol order."""

    days: list[date]
    symbols: list[str]
    close: np.ndarray          # all-adjusted
    raw_close: np.ndarray
    dollar_volume: np.ndarray  # raw close x raw volume
    returns: np.ndarray        # close-to-close, NaN on the first day or after a gap

    @classmethod
    def from_matrices(cls, days, symbols, close, raw_close, dollar_volume) -> StockData:
        close = np.asarray(close, dtype=float)
        returns = np.full_like(close, np.nan)
        returns[1:] = close[1:] / close[:-1] - 1
        return cls(list(days), list(symbols), close, np.asarray(raw_close, dtype=float),
                   np.asarray(dollar_volume, dtype=float), returns)

    def truncated(self, t: int) -> StockData:
        """Stock data cut off at close t."""
        return StockData(self.days[:t + 1], self.symbols, self.close[:t + 1], self.raw_close[:t + 1],
                         self.dollar_volume[:t + 1], self.returns[:t + 1])


def liquid_universe(data: StockData, end: int, history_days: int = P.HISTORY_DAYS,
                    size: int = P.UNIVERSE_SIZE) -> np.ndarray:
    """Column indices of the `size` most-traded stocks at close `end`, using data through `end` only."""
    complete = np.isfinite(data.close[end - history_days + 1:end + 1]).all(axis=0) & (data.raw_close[end] >= P.MIN_PRICE)
    liquidity = np.full(len(data.symbols), -np.inf)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        liquidity[complete] = np.nanmedian(data.dollar_volume[end - P.LIQUIDITY_DAYS + 1:end + 1][:, complete], axis=0)
    ranked = np.argsort(liquidity, kind="stable")[::-1][:size]
    return ranked[np.isfinite(liquidity[ranked])]


def month_end_days(data: StockData, include_last: bool = False) -> list[int]:
    """Last session of each month with a full 253-session window.

    The final session has no t+1 fill in a backtest; live, `include_last` adds it when it is a month-end.
    """
    days = [i for i in range(P.LOOKBACK, len(data.days) - 1) if data.days[i + 1].month != data.days[i].month]
    if include_last and len(data.days) - 1 >= P.LOOKBACK:
        days.append(len(data.days) - 1)
    return days


def momentum_legs(data: StockData, t: int, lookback: int = P.LOOKBACK, buckets: int = P.BUCKETS,
                  size: int = P.UNIVERSE_SIZE) -> tuple[np.ndarray, np.ndarray]:
    """(losers, winners): bottom and top 1/buckets of the t-lookback -> t-21 return; ties broken by symbol order."""
    universe = liquid_universe(data, t, P.HISTORY_DAYS, size)
    signal = data.close[t - P.SKIP] / data.close[t - lookback] - 1
    valid = universe[np.isfinite(signal[universe])]
    order = valid[np.lexsort((valid, signal[valid]))]  # column index = symbol order
    count = len(order) // buckets
    return order[:count], order[len(order) - count:]


def shrunk_betas(data: StockData, spy: np.ndarray, t: int, columns: np.ndarray) -> np.ndarray:
    """252-day OLS beta to SPY ending at t, shrunk as 0.6 * beta + 0.4."""
    stock_window = data.returns[t - P.BETA_DAYS + 1:t + 1][:, columns]
    spy_window = spy[t - P.BETA_DAYS + 1:t + 1]
    spy_dev = spy_window - spy_window.mean()
    beta = spy_dev @ (stock_window - stock_window.mean(axis=0)) / (spy_dev @ spy_dev)
    return P.BETA_SHRINK * beta + (1 - P.BETA_SHRINK)


def beta_neutral_targets(data: StockData, spy: np.ndarray, t: int, lookback: int = P.LOOKBACK,
                         buckets: int = P.BUCKETS, size: int = P.UNIVERSE_SIZE) -> np.ndarray:
    """Legs sized 1/beta_L and -1/beta_H (zero ex-ante beta), scaled together to 2x gross."""
    losers, winners = momentum_legs(data, t, lookback, buckets, size)
    weights = np.zeros(len(data.symbols))
    if len(winners) == 0 or len(losers) == 0:
        return weights
    beta_long = shrunk_betas(data, spy, t, winners).mean()
    beta_short = shrunk_betas(data, spy, t, losers).mean()
    scale = 2 / (1 / beta_long + 1 / beta_short)
    weights[winners] = scale / beta_long / len(winners)
    weights[losers] = -scale / beta_short / len(losers)
    return weights


@dataclass
class Book:
    """Daily series of one stock book, from the session after its first fill."""

    days: list[date]
    gross: np.ndarray
    net: np.ndarray
    turnover: np.ndarray  # sum |target - drifted| in units of equity
    orders: np.ndarray

    def frame(self) -> pd.DataFrame:
        """gross, net, turnover, orders indexed by date."""
        return pd.DataFrame({"gross": self.gross, "net": self.net, "turnover": self.turnover,
                             "orders": self.orders}, index=pd.Index(self.days, name="date"))


def run_book(targets: dict[int, np.ndarray], data: StockData, cost: float = P.STOCK_COST, borrow: float = P.BORROW,
             rate: float = 0.0, delay: int = P.MOMENTUM_DELAY) -> Book:
    """Drift, fill decision t at close t + delay, `cost` per side, daily borrow on shorts.

    Idle cash, 1 - sum(weights) with short proceeds credited, earns `rate` per year.
    """
    first_fill = min(targets) + delay
    weights = np.zeros(len(data.symbols))
    gross_list, net_list, turnover_list, order_list = [], [], [], []
    opening = (0.0, 0)
    for d in range(first_fill, len(data.days)):
        day_returns = np.nan_to_num(data.returns[d], nan=0.0)
        interest = rate / P.TRADING_DAYS * (1 - weights.sum())
        gross = weights @ day_returns + interest if d > first_fill else 0.0
        borrow_cost = borrow / P.TRADING_DAYS * -weights[weights < 0].sum()
        drifted = weights * (1 + day_returns) / (1 + gross)
        traded, count = 0.0, 0
        if d - delay in targets:
            change = targets[d - delay] - drifted
            traded, count = np.abs(change).sum(), int((np.abs(change) > 1e-12).sum())
            drifted = targets[d - delay]
        weights = drifted
        if d == first_fill:
            opening = (traded, count)  # charged on the first reported day
            continue
        trade_cost = traded * cost
        gross_list.append(gross)
        net_list.append((1 + gross) * (1 - trade_cost) - 1 - borrow_cost)
        turnover_list.append(traded)
        order_list.append(count)
    if net_list:
        net_list[0] -= opening[0] * cost
        turnover_list[0] += opening[0]
        order_list[0] += opening[1]
    return Book(data.days[first_fill + 1:], np.array(gross_list), np.array(net_list),
                np.array(turnover_list), np.array(order_list, dtype=int))


def vol_scaled(base: dict[int, np.ndarray], data: StockData,
               **book_options) -> tuple[dict[int, np.ndarray], dict[int, float]]:
    """Scale each month-end target by min(2, 12% / sigma), sigma from the unscaled book's last 126 net returns through t."""
    unscaled = run_book(base, data, **book_options)
    position = {day: i for i, day in enumerate(unscaled.days)}
    scaled, scales = {}, {}
    for t, weights in base.items():
        if data.days[t] not in position or position[data.days[t]] + 1 < P.SCALE_DAYS:
            continue
        end = position[data.days[t]]
        window = unscaled.net[end - P.SCALE_DAYS + 1:end + 1]
        assert unscaled.days[end] == data.days[t]  # the last return used is the decision close's own
        sigma = window.std(ddof=1) * np.sqrt(P.TRADING_DAYS)
        scales[t] = min(P.MAX_SCALE, P.TARGET_VOL / sigma)
        scaled[t] = scales[t] * weights
    return scaled, scales


# --------------------------------------------------------------------------------------------------
# The equal-risk blend
# --------------------------------------------------------------------------------------------------


@dataclass
class BlendSleeve:
    """One blend sleeve: its daily rows per $1 of its capital, and what moving capital in or out of it trades."""

    rows: dict[date, dict]       # date -> net, gross, turnover, orders
    exposure: dict[date, float]  # gross exposure per $ of sleeve capital after each close's trades
    cost: float                  # per side, on the exposure traded


def by_date(frame: pd.DataFrame) -> dict[date, dict]:
    """A date-indexed sleeve frame's rows keyed by date."""
    return {day: row for day, row in zip(frame.index, frame.to_dict("records"))}


def exposure_after_close(fills: dict[date, float], dates: list[date]) -> dict[date, float]:
    """Exposure in force after each session's close, from {fill date: new exposure}."""
    exposure, current = {}, 0.0
    for day in dates:
        current = fills.get(day, current)
        exposure[day] = current
    return exposure


def blend_weights(sleeves: dict[str, BlendSleeve], dates: list[date], i: int, lag: int = P.BLEND_LAG,
                  window: int = P.BLEND_WINDOW) -> np.ndarray | None:
    """Inverse-vol weights at month-end index i from each sleeve's last `window` net returns through close i - lag."""
    end = i - lag
    if end - window + 1 < 0:
        return None
    days = dates[end - window + 1:end + 1]
    sds = []
    for sleeve in sleeves.values():
        if not all(day in sleeve.rows for day in days):
            return None
        sds.append(np.std([sleeve.rows[day]["net"] for day in days], ddof=1))
    assert days[-1] == dates[i - lag] and (lag == 0 or days[-1] < dates[i])
    inverse = 1 / np.array(sds)
    return inverse / inverse.sum()


def simulate_blend(sleeves: dict[str, BlendSleeve], dates: list[date], month_end: np.ndarray, after: int,
                   last_index: int, with_costs: bool, lag: int = P.BLEND_LAG, window: int = P.BLEND_WINDOW,
                   delay: int = 0) -> tuple[pd.DataFrame, list[dict]]:
    """Daily blend returns per $1 and each rebalance's weights and cost.

    Weights decided at month-end close m (from returns through close m - lag) are traded at close m + delay.
    The blend opens at the first decision after index `after` with enough history for every sleeve.
    """
    column = "net" if with_costs else "gross"
    names = list(sleeves)
    candidates = [int(m) for m in np.flatnonzero(month_end) if after < m and m + delay < last_index]
    first = next(m for m in candidates if blend_weights(sleeves, dates, m, lag, window) is not None)
    decided = {m + delay: blend_weights(sleeves, dates, m, lag, window) for m in candidates if m >= first}
    if any(w is None for w in decided.values()):
        raise ValueError("A sleeve lost history after the blend started")

    def exposures(i: int) -> np.ndarray:
        return np.array([sleeves[name].exposure[dates[i]] for name in names])

    def cost_rates(i: int) -> np.ndarray:
        """Cost per $ of capital moved into or out of each sleeve at close i."""
        return np.array([sleeves[name].exposure[dates[i]] * sleeves[name].cost for name in names])

    start = first + delay
    values = decided[start].copy()
    opening = (np.abs(values) * cost_rates(start)).sum() if with_costs else 0.0
    values *= 1 - opening
    equity_before, rows = 1.0, []
    rebalances = [{"date": dates[start], "weights": decided[start], "cost": opening}]
    for i in range(start + 1, last_index + 1):
        day = dates[i]
        today = [sleeves[name].rows[day] for name in names]
        turnover = sum(v * row["turnover"] for v, row in zip(values, today))
        values = values * np.array([1 + row[column] for row in today])
        orders = sum(row["orders"] for row in today)
        if i in decided:
            equity = values.sum()
            change = np.abs(decided[i] * equity - values)
            cost = (change * cost_rates(i)).sum() if with_costs else 0.0
            values = decided[i] * (equity - cost)
            turnover += (change * exposures(i)).sum()
            rebalances.append({"date": day, "weights": decided[i], "cost": cost / equity})
        if i == start + 1:
            turnover += (decided[start] * exposures(start)).sum()  # the opening allocation
        equity = values.sum()
        rows.append({"date": day, "return": equity / equity_before - 1, "turnover": turnover / equity_before,
                     "orders": orders})
        equity_before = equity
    return pd.DataFrame(rows), rebalances


def blend_frame(sleeves, dates, month_end, after, last_index, **options) -> tuple[pd.DataFrame, list[dict]]:
    """Net and gross blend returns side by side (indexed by date), and the net run's rebalances."""
    net, rebalances = simulate_blend(sleeves, dates, month_end, after, last_index, True, **options)
    gross, _ = simulate_blend(sleeves, dates, month_end, after, last_index, False, **options)
    frame = net.rename(columns={"return": "net"}).set_index("date")
    frame["gross"] = gross["return"].to_numpy()
    return frame, rebalances


# --------------------------------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------------------------------


def longest_drawdown(equity: np.ndarray) -> int:
    """Most consecutive sessions spent below a previous equity peak."""
    longest = current = 0
    peak = equity[0]
    for value in equity[1:]:
        peak = max(peak, value)
        current = current + 1 if value < peak else 0
        longest = max(longest, current)
    return longest


def risk_summary(frame: pd.DataFrame, spy_on: dict[date, float]) -> dict:
    """The notebook's metrics for one date-indexed frame with net / gross / turnover / orders columns."""
    net, gross = frame["net"].to_numpy(), frame["gross"].to_numpy()
    years = len(net) / P.TRADING_DAYS
    equity = np.concatenate([[1.0], np.cumprod(1 + net)])
    sharpe = net.mean() / net.std(ddof=1) * np.sqrt(P.TRADING_DAYS)
    months = (1 + frame["net"]).groupby([d.strftime("%Y-%m") for d in frame.index]).prod() - 1
    worst = np.sort(net)[:max(1, int(len(net) * 0.05))]
    spy = np.array([spy_on[day] for day in frame.index])
    beta = np.polyfit(spy, net, 1)[0]
    return {
        "gross_cagr": np.prod(1 + gross) ** (1 / years) - 1, "net_cagr": equity[-1] ** (1 / years) - 1,
        "vol": net.std(ddof=1) * np.sqrt(P.TRADING_DAYS), "net_sharpe": sharpe,
        "sharpe_se": np.sqrt((1 + sharpe ** 2 / 2) / years),
        "max_dd": (equity / np.maximum.accumulate(equity) - 1).min(), "longest_dd_days": longest_drawdown(equity),
        "worst_day": net.min(), "worst_month": months.min(), "cvar_5pct": worst.mean(), "beta_spy": beta,
        "turnover_annual": frame["turnover"].sum() / years if "turnover" in frame else float("nan"),
        "orders": int(frame["orders"].sum()) if "orders" in frame else 0,
    }
