"""The replay is only worth trusting if it can't peek ahead or flatter a rule."""
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.services.backtester import intraday_replay as ir
from app.services.strategy import market_bias
from app.services.universe import universe

NO_COST = dict(cost_per_side=0.0)


def bars(opens, highs=None, lows=None):
    o = np.array(opens, dtype=float)
    return o, np.array(highs if highs else opens, dtype=float), np.array(lows if lows else opens, dtype=float)


def test_entry_is_the_entry_bars_open_and_flat_exit_is_the_flatten_bars_open():
    o, h, l = bars([100, 101, 103, 999])
    t = ir.simulate_trade(o, h, l, entry_idx=1, flatten_idx=2, **NO_COST)
    assert t.reason == "flatten" and t.exit_idx == 2
    assert t.gross == pytest.approx(103 / 101 - 1)     # the 999 bar after flatten is never seen


def test_costs_come_off_both_sides():
    o, h, l = bars([100, 100, 100])
    t = ir.simulate_trade(o, h, l, 0, 2, cost_per_side=5e-4)
    assert t.gross == 0.0 and t.ret == pytest.approx(-1e-3)


def test_stop_wins_when_a_bar_touches_both_stop_and_target():
    o, h, l = bars([100, 100, 100], [100, 110, 100], [100, 90, 100])
    t = ir.simulate_trade(o, h, l, 0, 2, stop_dist=5, target_dist=5, **NO_COST)
    assert t.reason == "stop" and t.gross == pytest.approx(-0.05)


def test_gap_through_the_stop_fills_at_the_worse_open():
    o, h, l = bars([100, 90, 90], [100, 91, 90], [100, 89, 90])
    t = ir.simulate_trade(o, h, l, 0, 2, stop_dist=5, **NO_COST)
    assert t.reason == "stop" and t.gross == pytest.approx(-0.10)


def test_target_gap_up_and_target_fill():
    o, h, l = bars([100, 100, 100], [100, 106, 100], [100, 100, 100])
    t = ir.simulate_trade(o, h, l, 0, 2, stop_dist=5, target_dist=5, **NO_COST)
    assert t.reason == "target" and t.gross == pytest.approx(0.05)


def test_short_profits_when_price_falls_and_stops_above():
    o, h, l = bars([100, 95, 95])
    assert ir.simulate_trade(o, h, l, 0, 2, side="short", **NO_COST).gross == pytest.approx(0.05)
    o, h, l = bars([100, 100, 100], [100, 106, 100], [100, 100, 100])
    t = ir.simulate_trade(o, h, l, 0, 2, side="short", stop_dist=5, **NO_COST)
    assert t.reason == "stop" and t.gross == pytest.approx(-0.05)
    o, h, l = bars([100, 100, 100], [100, 100, 100], [100, 94, 100])
    t = ir.simulate_trade(o, h, l, 0, 2, side="short", target_dist=5, **NO_COST)
    assert t.reason == "target" and t.gross == pytest.approx(0.05)


def test_entry_at_or_after_the_flatten_is_no_trade():
    o, h, l = bars([100, 100])
    assert ir.simulate_trade(o, h, l, 1, 1) is None
    assert ir.simulate_trade(o, h, l, 0, 5) is None


def _days(n, start=date(2025, 1, 2)):
    return [start + timedelta(days=i) for i in range(n)]


def test_daily_stats_on_a_known_series():
    st = ir.daily_stats(pd.Series([0.01, 0.03], index=_days(2)))
    assert st["mean_bps"] is None                 # too few days to mean anything
    st = ir.daily_stats(pd.Series([0.01, 0.02, 0.03], index=_days(3)))
    assert st["mean_bps"] == 200 and st["t"] == pytest.approx(3.46, abs=0.01) and st["hit"] == 1.0


def test_gate_rejects_noise_and_losers_and_only_reads_the_holdout():
    rng = np.random.default_rng(1)
    days = _days(600)
    noise = pd.Series(rng.normal(0, 0.01, 600), index=days)
    assert ir.passes_gate(noise)[0] is False
    assert ir.passes_gate(noise.abs() * -1)[0] is False
    good = noise.abs() * 0.5 + 0.002
    assert ir.passes_gate(good)[0] is True
    # A rule that only made money BEFORE the holdout must not pass
    early = _days(300, date(2023, 1, 2))
    assert ir.passes_gate(pd.concat([pd.Series(0.01, index=early), noise.iloc[:300]]))[0] is False


def test_gate_requires_beating_the_baseline():
    rng = np.random.default_rng(2)
    days = _days(600)
    a = pd.Series(rng.normal(0.002, 0.005, 600), index=days)
    ok, why = ir.passes_gate(a, baseline=a + 0.001)
    assert ok is False and "beat" in why[-1]
    ok, _ = ir.passes_gate(a, baseline=a - 0.003)
    assert ok is True


def test_portfolio_day_caps_positions_and_sizes_them():
    assert ir.portfolio_day(np.array([0.01] * 10)) == pytest.approx(0.006)
    assert ir.portfolio_day(np.array([])) == 0.0


# ── Shared with the live bot: the split out functions must behave exactly as before ──

def test_bias_from_series_votes():
    up = pd.Series(np.linspace(100, 150, 260))
    assert market_bias.bias_from_series(up, pd.Series([14.0]))["bias"] == "bull"
    down = pd.Series(np.linspace(150, 100, 260))
    ctx = market_bias.bias_from_series(down, pd.Series([35.0]))
    assert ctx["bias"] == "bear" and ctx["score"] == -5
    # A sharp recent drop inside a long uptrend stays out of "bear": the slow averages still vote up.
    dip = pd.Series(np.r_[np.linspace(100, 150, 240), np.linspace(150, 144, 20)])
    assert market_bias.bias_from_series(dip, pd.Series([20.0]))["bias"] != "bear"


def test_pick_candidates_filters_day_picks_to_liquid_range_and_keeps_swing_separate():
    n = 30
    rng = np.random.default_rng(3)
    m = pd.DataFrame({
        "rs_63d": rng.normal(size=n), "ret_63d": rng.normal(size=n), "ret_5d": rng.normal(size=n),
        "rsi": rng.uniform(20, 80, n), "atr_pct": rng.uniform(0.01, 0.09, n), "pct_from_high": -rng.uniform(0, 0.4, n),
        "dist_ma50": rng.normal(0, 0.05, n), "vol_surge": rng.uniform(0.5, 3, n), "dollar_vol_m": rng.uniform(50, 900, n),
        "above_ma50": rng.integers(0, 2, n).astype(bool),
    }, index=[f"T{i}" for i in range(n)])
    swing, day = universe.pick_candidates(m, "bull", 5, 5)
    assert len(swing) == 5 and not set(swing) & set(day)
    assert all(0.015 <= m.at[t, "atr_pct"] <= 0.07 and m.at[t, "dollar_vol_m"] > 100 for t in day)


def test_daily_metrics_matches_the_live_screen():
    rng = np.random.default_rng(4)
    n = 300
    close = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.02, n))))
    df = pd.DataFrame({"close": close, "high": close * 1.01, "low": close * 0.99, "volume": rng.uniform(1e6, 3e6, n)})
    spy = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))))
    spy_ret = spy / spy.shift(63) - 1
    table = ir.daily_metrics(df, spy_ret)
    for i in (100, 200, 299):
        live = universe._metrics(df.iloc[max(0, i - 251):i + 1].rename(columns=str.title), float(spy_ret.iloc[i]))
        mine = table.loc[i]
        for k in ("rs_63d", "ret_63d", "ret_5d", "atr_pct", "pct_from_high", "dist_ma50", "vol_surge"):
            assert float(mine[k]) == pytest.approx(live[k], abs=1e-6), k
        assert float(mine["rsi"]) == pytest.approx(live["rsi"], abs=1.5)      # ewm warm-up differs slightly on a 1y window
        assert bool(mine["above_ma50"]) == live["above_ma50"]
