"""Risk-managed blend (app/services/blend): the notebook's rules, look-ahead safety and order logic."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from app.services.blend import core, data, live, pipeline
from app.services.blend import params as P

ET = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------------------- noise sleeve

def test_decide_enters_exits_and_holds():
    assert core.decide(0, 101, upper=100, lower=95, vwap=98) == 1
    assert core.decide(0, 94, upper=100, lower=95, vwap=98) == -1
    assert core.decide(0, 97, upper=100, lower=95, vwap=98) == 0
    # A long stays while price is above both the band and VWAP, exits below either.
    assert core.decide(1, 102, upper=100, lower=95, vwap=101) == 1
    assert core.decide(1, 99, upper=100, lower=95, vwap=101) == 0
    # Below VWAP but still above the band: the exit and the re-entry net out (the notebook's rule).
    assert core.decide(1, 100.5, upper=100, lower=95, vwap=101) == 1
    # An exit below the lower band reverses straight into a short.
    assert core.decide(1, 94, upper=100, lower=95, vwap=98) == -1
    assert core.decide(-1, 96, upper=100, lower=95, vwap=97) == 0


def test_decision_minutes_full_and_half_day():
    full = core.decision_minutes(389)
    assert full[0] == 29 and full[-1] == 359 and len(full) == 12  # 10:00 ... 15:30
    half = core.decision_minutes(209)
    assert half[-1] == 179  # 12:30 on a 13:00 close


def _grid(days: int = 20, seed: int = 0) -> core.MinuteGrid:
    rng = np.random.default_rng(seed)
    closes = 100 * np.exp(np.cumsum(rng.normal(0, 0.0005, size=(days, 390)), axis=1))
    opens = np.concatenate([closes[:, :1], closes[:, :-1]], axis=1)
    return core.MinuteGrid(
        "SPY", [date(2024, 1, 1) + pd.Timedelta(days=k) for k in range(days)], np.full(days, 390),
        open=opens, high=np.maximum(opens, closes) + 0.01, low=np.minimum(opens, closes) - 0.01, close=closes,
        volume=np.full((days, 390), 1000.0), adjusted_close=closes[:, -1].copy(), official_close=closes[:, -1].copy())


def test_day_inputs_use_no_future_minutes_or_days():
    grid = _grid()
    day, m = 17, 59
    before = core.day_inputs(grid, day)
    grid.close[day, m + 1:] *= 1.5  # later minutes today
    grid.high[day, m + 1:] *= 1.5
    grid.close[day + 1:] *= 2  # later days
    grid.adjusted_close[day:] *= 3  # today's and later daily closes
    after = core.day_inputs(grid, day)
    for key in ("upper", "lower", "vwap"):
        assert after[key][m] == pytest.approx(before[key][m])
    assert after["leverage"] == pytest.approx(before["leverage"])


def test_day_inputs_need_warmup_and_cap_leverage():
    grid = _grid()
    assert core.day_inputs(grid, 14) is None  # needs 15 prior daily closes
    grid.adjusted_close[:] = 100 * np.exp(np.cumsum(np.full(20, 1e-6) * np.arange(20)))
    assert core.day_inputs(grid, 16)["leverage"] == P.NOISE.max_leverage


def test_trade_day_breakout_long_held_to_the_close():
    grid = _grid()
    day = 17
    inputs = core.day_inputs(grid, day)
    flat = inputs["open"]
    for array in (grid.open, grid.high, grid.low, grid.close):
        array[day, :30] = flat
        array[day, 30:] = flat + 5  # stays well above the band after the breakout
    grid.close[day, 29] = inputs["upper"][29] + 1  # breaks out at the 10:00 decision
    assert flat + 5 > np.nanmax(inputs["upper"])
    grid.official_close[day] = flat + 6
    result = core.trade_day(grid, day, P.NOISE, 100_000)
    (trade,) = result["trades"]
    shares = int(100_000 * inputs["leverage"] / inputs["open"])
    assert trade["side"] == 1 and trade["entry_minute"] == 30 and trade["exit_reason"] == "close"
    assert trade["gross"] == pytest.approx(shares * 1.0)  # filled at flat + 5, out at the official close flat + 6
    assert result["net"] == pytest.approx(result["gross"] - trade["costs"])


# ---------------------------------------------------------------------------------------- vol-managed SPY

def test_month_end_flags_use_the_next_session_for_the_last_day():
    dates = [date(2024, 1, 30), date(2024, 1, 31)]
    assert list(core.month_end_flags(dates)) == [False, False]
    assert list(core.month_end_flags(dates, date(2024, 2, 1))) == [False, True]


def test_lagged_vol_weights_hand_check_and_lag():
    rng = np.random.default_rng(1)
    dates = list(pd.bdate_range("2020-01-01", "2021-12-31").date)
    returns = np.concatenate([[np.nan], rng.normal(0, 0.01, len(dates) - 1)])
    month_end = core.month_end_flags(dates)
    weights = core.lagged_vol_weights(returns, month_end, lag=1)
    i = sorted(weights)[3]
    rvs = [np.mean(returns[m - 21:m] ** 2) for m in np.flatnonzero(month_end) if 22 <= m <= i]
    assert weights[i] == pytest.approx(min(P.VOL_CAP, np.mean(rvs) / rvs[-1]))
    # Lag 1: the decision day's own return is not used.
    changed = returns.copy()
    changed[i] = 0.5
    assert core.lagged_vol_weights(changed, month_end, lag=1)[i] == weights[i]
    assert core.lagged_vol_weights(changed, month_end, lag=0)[i] != core.lagged_vol_weights(returns, month_end, lag=0)[i]


# ---------------------------------------------------------------------------------------- momentum

def _stocks(days: int = 560, symbols: int = 60, seed: int = 2) -> tuple[core.StockData, np.ndarray]:
    rng = np.random.default_rng(seed)
    dates = list(pd.bdate_range("2021-01-04", periods=days).date)
    market = rng.normal(0.0003, 0.01, days)
    betas = rng.uniform(0.5, 1.5, symbols)
    drift = rng.normal(0, 0.001, symbols)
    returns = market[:, None] * betas + drift + rng.normal(0, 0.015, (days, symbols))
    close = 20 * np.exp(np.cumsum(returns, axis=0))
    volume = rng.uniform(1e5, 1e6, (days, symbols))
    stocks = core.StockData.from_matrices(dates, [f"S{k:03d}" for k in range(symbols)], close, close, close * volume)
    return stocks, np.concatenate([[np.nan], market[1:]])


def test_momentum_legs_and_beta_neutral_targets():
    stocks, spy = _stocks()
    t = core.month_end_days(stocks)[0]
    losers, winners = core.momentum_legs(stocks, t)
    signal = stocks.close[t - 21] / stocks.close[t - 252] - 1
    assert len(winners) == len(losers) == 6
    assert signal[winners].min() > signal[losers].max()
    w = core.beta_neutral_targets(stocks, spy, t)
    assert np.abs(w).sum() == pytest.approx(2.0)
    beta_long = core.shrunk_betas(stocks, spy, t, winners).mean()
    beta_short = core.shrunk_betas(stocks, spy, t, losers).mean()
    assert w[winners].sum() * beta_long + w[losers].sum() * beta_short == pytest.approx(0, abs=1e-12)


def test_momentum_targets_have_no_look_ahead():
    stocks, spy = _stocks()
    ends = core.month_end_days(stocks)
    base = {t: core.beta_neutral_targets(stocks, spy, t) for t in ends}
    scaled, scales = core.vol_scaled(base, stocks)
    t = max(scaled)
    cut = stocks.truncated(t)
    cut_ends = [m for m in core.month_end_days(cut) + [t] if m <= t]
    cut_base = {m: core.beta_neutral_targets(cut, spy[:t + 1], m) for m in cut_ends}
    cut_scaled, _ = core.vol_scaled(cut_base, cut)
    assert np.array_equal(cut_scaled[t], scaled[t])
    assert 0 < scales[t] <= P.MAX_SCALE


def test_run_book_charges_costs_and_borrow():
    stocks, _ = _stocks(days=10, symbols=2)
    stocks.returns[:] = 0.01
    targets = {2: np.array([1.0, -0.5])}
    book = core.run_book(targets, stocks, cost=0.001, borrow=0.05, delay=1)
    # First reported day (index 4): opening trade of 1.5 charged, gross = 1.0*1% - 0.5*1% = 0.5%
    assert book.days[0] == stocks.days[4]
    assert book.gross[0] == pytest.approx(0.005)
    assert book.net[0] == pytest.approx(0.005 - 0.05 / 252 * 0.5 - 1.5 * 0.001)
    assert book.turnover[0] == pytest.approx(1.5)


# ---------------------------------------------------------------------------------------- blend

def test_blend_weights_are_inverse_vol_and_lagged():
    dates = list(pd.bdate_range("2022-01-03", periods=200).date)
    rng = np.random.default_rng(3)
    sleeves = {name: core.BlendSleeve({d: {"net": r} for d, r in zip(dates, rng.normal(0, sd, 200))}, {}, 0.0)
               for name, sd in (("a", 0.01), ("b", 0.02), ("c", 0.04))}
    i = 180
    w = core.blend_weights(sleeves, dates, i, lag=1, window=126)
    sds = [np.std([s.rows[d]["net"] for d in dates[i - 126:i]], ddof=1) for s in sleeves.values()]
    expected = (1 / np.array(sds)) / (1 / np.array(sds)).sum()
    assert np.allclose(w, expected) and w.sum() == pytest.approx(1.0)
    sleeves["a"].rows[dates[i]]["net"] = 5.0  # the decision day's own return is not used
    assert np.allclose(core.blend_weights(sleeves, dates, i, lag=1, window=126), w)
    assert core.blend_weights(sleeves, dates, 100, lag=1, window=126) is None


def test_pipeline_builds_sleeves_and_blend_end_to_end():
    stocks, spy_return = _stocks(days=900, symbols=60, seed=4)
    spy_close = 300 * np.cumprod(np.nan_to_num(1 + spy_return, nan=1.0))
    grids = {}
    for k, symbol in enumerate(P.NOISE_SYMBOLS):
        g = _grid(days=len(stocks.days), seed=10 + k)
        g.days = stocks.days
        grids[symbol] = g
    import app.services.blend.params as params
    original = params.VOL_HISTORY_START
    params.VOL_HISTORY_START = stocks.days[0].isoformat()
    try:
        md = pipeline.MarketData(stocks.days, spy_close, grids, stocks)
        sleeves = pipeline.build_sleeves(md)
        blend, rebalances = pipeline.run_blend(sleeves)
    finally:
        params.VOL_HISTORY_START = original
    assert len(blend) > 50 and np.isfinite(blend["net"]).all()
    for r in rebalances:
        assert r["weights"].sum() == pytest.approx(1.0)


# ---------------------------------------------------------------------------------------- live order logic

def test_momentum_orders_round_cross_and_respect_borrow():
    targets = {"WIN": 0.02, "LOSE": -0.02, "HARD": -0.02, "FLIP": -0.01}
    held = {"OLD": 10, "FLIP": 5, "WIN": 3}
    prices = {"WIN": 33.0, "LOSE": 40.0, "HARD": 10.0, "FLIP": 20.0, "OLD": 5.0}
    borrowable = {"LOSE": True, "FLIP": True, "HARD": False}
    changes = {s: (c, t) for s, c, t in live.momentum_orders(targets, 50_000, held, prices, borrowable)}
    assert changes["WIN"] == (3, 30)       # int(0.02 * 50,000 / 33) = 30
    assert changes["LOSE"] == (0, -25)
    assert "HARD" not in changes           # cannot be borrowed: no new short
    assert changes["FLIP"] == (5, -25)     # crosses zero: closed first, then shorted (see _fill_momentum)
    assert changes["OLD"] == (10, 0)       # no longer a target: sold


# ---------------------------------------------------------------------------------------- data helpers

@pytest.mark.parametrize("asset, expected", [
    ({"symbol": "AAPL", "name": "Apple Inc. Common Stock", "exchange": "NASDAQ", "tradable": True}, True),
    ({"symbol": "BRK.B", "name": "Berkshire Hathaway Inc. Class B", "exchange": "NYSE", "tradable": True}, True),
    ({"symbol": "O", "name": "Realty Income Corporation", "exchange": "NYSE", "tradable": True}, True),
    ({"symbol": "VNO", "name": "Vornado Realty Trust", "exchange": "NYSE", "tradable": True}, True),
    ({"symbol": "SPY", "name": "SPDR S&P 500 ETF Trust", "exchange": "ARCA", "tradable": True}, False),
    ({"symbol": "QQQ", "name": "Invesco QQQ Trust, Series 1", "exchange": "NASDAQ", "tradable": True}, False),
    ({"symbol": "IBIT", "name": "iShares Bitcoin Trust ETF", "exchange": "NASDAQ", "tradable": True}, False),
    ({"symbol": "GBTC", "name": "Grayscale Bitcoin Trust", "exchange": "NYSE", "tradable": True}, False),
    ({"symbol": "ABCDW", "name": "ABCD Corp Warrants", "exchange": "NASDAQ", "tradable": True}, False),
    ({"symbol": "BAC.PL", "name": "Bank of America Preferred", "exchange": "NYSE", "tradable": True}, False),
])
def test_common_stock_filter(asset, expected):
    assert data.is_common_stock(asset) is expected


def test_build_grid_places_minutes_and_handles_half_days():
    days = [date(2024, 11, 27), date(2024, 11, 29)]  # the 29th closes at 13:00
    calendar = pd.DataFrame({
        "open": [datetime(2024, 11, 27, 9, 30, tzinfo=ET), datetime(2024, 11, 29, 9, 30, tzinfo=ET)],
        "close": [datetime(2024, 11, 27, 16, 0, tzinfo=ET), datetime(2024, 11, 29, 13, 0, tzinfo=ET)],
        "minutes": [390, 210]}, index=days)
    times = pd.DatetimeIndex([datetime(2024, 11, 27, 9, 29, tzinfo=ET), datetime(2024, 11, 27, 9, 30, tzinfo=ET),
                              datetime(2024, 11, 27, 15, 59, tzinfo=ET), datetime(2024, 11, 29, 12, 59, tzinfo=ET),
                              datetime(2024, 11, 29, 13, 0, tzinfo=ET)]).tz_convert("UTC")
    minutes = pd.DataFrame({c: [1.0, 2.0, 3.0, 4.0, 5.0] for c in ("open", "high", "low", "close", "volume")},
                           index=times)
    closes = pd.Series([10.0, 11.0], index=days)
    grid = data.build_grid("SPY", minutes, calendar, closes, closes)
    assert grid.days == days and list(grid.session_minutes) == [390, 210]
    assert grid.close[0, 0] == 2.0 and grid.close[0, 389] == 3.0  # the 9:29 pre-market bar is dropped
    assert grid.close[1, 209] == 4.0 and np.isnan(grid.close[1, 210])  # 13:00 is after the half day's close
    assert grid.last_minute(1) == 209
