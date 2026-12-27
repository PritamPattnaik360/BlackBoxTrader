"""
Research: sweep the blend's idle cash into a T-bill ETF.

    cd backend; python ../scripts/research_cash_sweep.py

The blend backtest assumes idle cash earns nothing, and much of the account is idle overnight: all of the noise
sleeve's capital, the vol-managed sleeve's unused share, and the momentum sleeve's capital (its longs and shorts
roughly offset). This tests holding that cash in a T-bill ETF.

RULES, FIXED BEFORE THE FIRST RUN (2026-12-08):
- At each close, target T-bill holding = min(idle cash - 2% of equity, 1.8 x equity - the other overnight
  positions), never below 0. Idle cash = equity - long market value + short market value (what Alpaca shows
  as cash), so the holding never creates a margin debit (Alpaca charges 6.5%/yr on overnight debits).
  1.8x keeps overnight gross under Reg T's 2x with a margin of safety.
- Trade only when the holding is above target (sell at once), more than 5% of equity below it, or at a
  month-end rebalance. Cost 1 bp per side (ETF_COST).
- T-bill return: BIL, all-adjusted (after its fee). SGOV, the cheaper fund to use live, only starts in 2020.
- Check every day: next morning's day-trading buying power, 4 x (equity - 30% maintenance on every overnight
  position), must cover the noise sleeve's largest possible intraday position (2x its capital) with room.

Reported: return, volatility, Sharpe and drawdown with and without the sweep, Sharpe of returns in excess of
T-bills (the sweep should not change this much: interest is not skill), and the margin checks.
"""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from blend_backtest import load  # noqa: E402

from app.services.blend import core, data, pipeline  # noqa: E402
from app.services.blend import params as P  # noqa: E402

END = date(2026, 12, 4)
BUFFER, GROSS_CAP, BAND, MAINTENANCE = 0.02, 1.8, 0.05, 0.30
DEBIT_RATE = 0.065  # Alpaca's yearly rate on overnight margin debits
LIVE_COSTS_BPS = (1.0, 5.0)
NOISE_MAX = 2.0  # largest intraday position per $ of noise capital


def vol_spy_exposure(sleeves: pipeline.Sleeves) -> pd.Series:
    """SPY exposure per $ of the vol sleeve after each close (vol_spy_sleeve's loop, with costs)."""
    dates, r, weights = sleeves.spy_dates, sleeves.spy_return, sleeves.vol_weights
    first = min(weights)
    spy_value = weights[first]
    cash = 1.0 - spy_value - P.ETF_COST * spy_value
    exposure, returns, before = {}, {}, 1.0
    for i in range(first + 1, sleeves.last_complete + 1):
        spy_value *= 1 + r[i]
        if sleeves.month_end[i] and i > first and i < sleeves.last_complete:
            equity = spy_value + cash
            target = weights[i] * equity
            cash = equity - target - P.ETF_COST * abs(target - spy_value)
            spy_value = target
        equity = spy_value + cash
        exposure[dates[i]], returns[dates[i]] = spy_value / equity, equity / before - 1
        before = equity
    check = pd.Series(returns)
    assert np.allclose(check.to_numpy(), sleeves.vol_spy["net"].reindex(check.index).to_numpy()), "vol sleeve mismatch"
    return pd.Series(exposure)


def book_legs(targets: dict, d: core.StockData) -> pd.DataFrame:
    """Long and short gross per $ of the momentum sleeve after each close (run_book's loop)."""
    first_fill = min(targets) + P.MOMENTUM_DELAY
    weights = np.zeros(len(d.symbols))
    rows = {}
    for t in range(first_fill, len(d.days)):
        day_returns = np.nan_to_num(d.returns[t], nan=0.0)
        gross = weights @ day_returns if t > first_fill else 0.0
        weights = weights * (1 + day_returns) / (1 + gross)
        if t - P.MOMENTUM_DELAY in targets:
            weights = targets[t - P.MOMENTUM_DELAY]
        rows[d.days[t]] = (weights[weights > 0].sum(), -weights[weights < 0].sum())
    return pd.DataFrame.from_dict(rows, orient="index", columns=["long", "short"])


def blend_values(sleeves: pipeline.Sleeves, blend: pd.DataFrame) -> pd.DataFrame:
    """Each sleeve's share of the blend after each close (simulate_blend's net loop)."""
    s, dates = sleeves.blend, sleeves.spy_dates
    names = list(s)
    first_rebalance = min(sleeves.vol_weights)
    candidates = [int(m) for m in np.flatnonzero(sleeves.month_end) if first_rebalance < m < sleeves.last_complete]
    first = next(m for m in candidates if core.blend_weights(s, dates, m) is not None)
    decided = {m: core.blend_weights(s, dates, m) for m in candidates if m >= first}
    rates = lambda i: np.array([s[n].exposure[dates[i]] * s[n].cost for n in names])  # noqa: E731
    values = decided[first] * (1 - (np.abs(decided[first]) * rates(first)).sum())
    shares, returns, before = {}, {}, 1.0
    for i in range(first + 1, sleeves.last_complete + 1):
        values = values * np.array([1 + s[n].rows[dates[i]]["net"] for n in names])
        if i in decided:
            equity = values.sum()
            cost = (np.abs(decided[i] * equity - values) * rates(i)).sum()
            values = decided[i] * (equity - cost)
        equity = values.sum()
        shares[dates[i]], returns[dates[i]] = values / equity, equity / before - 1
        before = equity
    check = pd.Series(returns)
    assert np.allclose(check.to_numpy(), blend["net"].reindex(check.index).to_numpy()), "blend mismatch"
    return pd.DataFrame.from_dict(shares, orient="index", columns=names)


def summary(net: pd.Series, bills: pd.Series, spy_on: dict) -> dict:
    frame = pd.DataFrame({"net": net, "gross": net})
    s = core.risk_summary(frame, spy_on)
    excess = net - bills.reindex(net.index)
    s["excess_sharpe"] = excess.mean() / excess.std(ddof=1) * np.sqrt(P.TRADING_DAYS)
    return s


def live_timing(blend, idle, risky, bil, month_ends: set) -> pd.DataFrame:
    """The sweep as the live engine trades it. Each morning the target comes from the previous close's cash;
    on days with monthly orders (month end and the momentum fill after it) it is also capped by what will be
    left once they fill. The day's T-bill return is earned on what was held the night before."""
    from app.services.blend import sweep as live_sweep
    days = list(blend.index)
    rows, held, top_up = [], 0.0, True
    for i, day in enumerate(days):
        ret = blend.at[day, "net"] + held * bil[day]
        cost = 0.0
        now = held * (1 + bil[day]) / (1 + ret)
        if i > 0:
            prev = days[i - 1]
            monthly = day in month_ends or prev in month_ends
            target = live_sweep.target_value(1.0, idle.get(prev, 0.0), risky.get(prev, 0.0))
            if monthly:
                target = min(target, live_sweep.target_value(1.0, idle.get(day, 0.0), risky.get(day, 0.0)))
            if live_sweep.should_trade(now, target, 1.0, top_up):
                cost, now = abs(target - now), target
            top_up = monthly
        held = now
        debit = max(0.0, held - idle.get(day, 0.0)) * DEBIT_RATE / P.TRADING_DAYS
        rows.append({"date": day, "held": held, **{f"net_{c}": ret - cost * c / 1e4 - debit for c in LIVE_COSTS_BPS}})
    return pd.DataFrame(rows).set_index("date")


def main() -> None:
    md = load(END)
    sleeves = pipeline.build_sleeves(md)
    blend, _ = pipeline.run_blend(sleeves)
    dates, spy_on = md.spy_dates, dict(zip(md.spy_dates, sleeves.spy_return))
    shares = blend_values(sleeves, blend)
    e_spy = vol_spy_exposure(sleeves).reindex(shares.index)
    legs = book_legs(sleeves.momentum_targets, md.stocks).reindex(shares.index)
    bil_close = data.daily_closes("BIL", date.fromisoformat(P.DAILY_START), END, "all").reindex(dates)
    bil = (bil_close / bil_close.shift(1) - 1).reindex(blend.index).fillna(0.0)
    month_end = dict(zip(dates, sleeves.month_end))

    v_n, v_s, v_m = shares["noise"], shares["vol_spy"], shares["momentum"]
    idle = v_n + v_s * (1 - e_spy) + v_m * (1 - legs["long"] + legs["short"])
    risky = v_s * e_spy + v_m * (legs["long"] + legs["short"])
    target = np.maximum(0.0, np.minimum(idle - BUFFER, GROSS_CAP - risky))

    held, rows = 0.0, []
    for day in blend.index:
        r_bil = bil[day]
        ret = blend.at[day, "net"] + held * r_bil
        held_drift = held * (1 + r_bil) / (1 + ret)
        aim = target.get(day, 0.0)
        trade = held_drift > aim + 1e-9 or aim - held_drift > BAND or month_end.get(day, False)
        cost = abs(aim - held_drift) * P.ETF_COST if trade else 0.0
        held = aim if trade else held_drift
        gross = risky.get(day, 0.0) + held
        dtbp = 4 * (1 - MAINTENANCE * gross)
        rows.append({"date": day, "net": ret - cost, "held": held, "traded": trade and cost > 0, "cost": cost,
                     "gross": gross, "dtbp_cover": dtbp / (NOISE_MAX * v_n.get(day, 0.0)),
                     "capped": aim < idle.get(day, 0.0) - BUFFER - 1e-9})
    sweep = pd.DataFrame(rows).set_index("date")

    base_s = summary(blend["net"], bil, spy_on)
    sweep_s = summary(sweep["net"], bil, spy_on)
    years = len(sweep) / P.TRADING_DAYS
    pct, two = "{:.1%}".format, "{:.2f}".format
    print(f"\n{blend.index[0]} to {blend.index[-1]} ({years:.1f} years), net of costs")
    table = pd.DataFrame({"blend (cash earns 0)": base_s, "blend + T-bill sweep": sweep_s}).T
    print(table[["net_cagr", "vol", "net_sharpe", "excess_sharpe", "max_dd", "worst_month"]].to_string(formatters={
        "net_cagr": pct, "vol": pct, "net_sharpe": two, "excess_sharpe": two, "max_dd": pct, "worst_month": pct}))
    print(f"\nT-bill holding: average {sweep['held'].mean():.0%} of equity (min {sweep['held'].min():.0%}, "
          f"max {sweep['held'].max():.0%}); BIL returned {(1 + bil).prod() ** (1 / years) - 1:.2%} a year")
    print(f"sweep trades: {sweep['traded'].sum() / years:.0f} a year, costing {sweep['cost'].sum() / years:.3%} a year")
    print(f"overnight gross incl. T-bills: average {sweep['gross'].mean():.2f}x, max {sweep['gross'].max():.2f}x "
          f"(Reg T limit 2x); the 1.8x cap held the sweep back on {sweep['capped'].mean():.0%} of days")
    print(f"day-trading buying power / largest noise position: min {sweep['dtbp_cover'].min():.1f}x, "
          f"median {sweep['dtbp_cover'].median():.1f}x (needs > 1)")
    added = pd.DataFrame({"blend": blend["net"], "sweep": sweep["net"], "BIL": bil})
    by_year = (1 + added).groupby([d.year for d in added.index]).prod() - 1
    by_year["added"] = by_year["sweep"] - by_year["blend"]
    print("\nby year:\n" + by_year.map(pct).to_string())
    live = live_timing(blend, idle, risky, bil, set(md.spy_dates[i] for i in sleeves.vol_weights))
    live_s = {c: summary(live[f"net_{c}"], bil, spy_on) for c in LIVE_COSTS_BPS}
    print("\nAS TRADED LIVE (blend/sweep.py: decided from last night's cash, bought or sold the next morning; added 2026-12-26)")
    for c, s in live_s.items():
        print(f"  {c:g} bp per side: return {s['net_cagr']:.1%}, vol {s['vol']:.1%}, Sharpe {s['net_sharpe']:.2f}, "
              f"over T-bills {s['excess_sharpe']:.2f}, worst drop {s['max_dd']:.1%}")
    debit = (live["held"] - idle.reindex(live.index)).clip(lower=0)
    print(f"  T-bills held: average {live['held'].mean():.0%}; nights with a margin debit {int((debit > 0).sum())} of "
          f"{len(live)}, largest {debit.max():.1%} of equity, costing {debit.mean() * DEBIT_RATE:.4%} a year (included); "
          f"overnight gross max {(risky.reindex(live.index) + live['held']).max():.2f}x")
    out = data.CACHE / "research"
    out.mkdir(parents=True, exist_ok=True)
    sweep.to_csv(out / "cash_sweep_daily.csv")


if __name__ == "__main__":
    main()
