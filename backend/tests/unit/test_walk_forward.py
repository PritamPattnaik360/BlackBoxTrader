"""Walk-forward harness and portfolio strategies: timing, costs, and no look-ahead."""
import numpy as np
import pandas as pd
import pytest

from app.services.backtester import portfolio_strategies as ps
from app.services.backtester import synthetic
from app.services.backtester.walk_forward import (
    Candidate, portfolio_returns, stateful_entries, walk_forward,
)


def _panel(names, n=2600, seed=0, start="2005-01-03"):
    frames = {t: synthetic.make_ohlcv(n=n, seed=seed + i, start=start) for i, t in enumerate(names)}
    p = {k: pd.DataFrame({t: f[k] for t, f in frames.items()}) for k in ["open", "high", "low", "close", "volume"]}
    return p


@pytest.fixture(scope="module")
def etf():
    p = _panel(ps.ETF_UNIVERSE)
    p["aux"] = pd.DataFrame({"^VIX": 15 + p["close"]["SPY"].pct_change().rolling(20).std().fillna(0.01) * 1000})
    return p


@pytest.fixture(scope="module")
def stocks(etf):
    p = _panel(ps.STOCKS_2005, seed=100)
    p["aux"] = etf["close"][["SPY"]]
    return p


def test_weight_earns_next_open_to_following_open():
    idx = pd.bdate_range("2020-01-01", periods=5)
    o = pd.DataFrame({"A": [100, 110, 121, 121, 121]}, index=idx, dtype=float)
    panel = {k: o for k in ["open", "high", "low", "close"]}
    w = pd.DataFrame({"A": [1.0, 0, 0, 0, 0]}, index=idx)     # decided at close of day 0
    r = portfolio_returns(panel, w, cost_bps=0)
    # held from open of day 1 to open of day 2: 121/110 - 1
    assert r["net"].iloc[0] == 0
    assert r["net"].iloc[1] == pytest.approx(0.10)
    assert r["net"].iloc[2:].abs().sum() == 0


def test_costs_charged_on_each_change():
    idx = pd.bdate_range("2020-01-01", periods=4)
    o = pd.DataFrame({"A": [100.0] * 4}, index=idx)
    panel = {k: o for k in ["open", "high", "low", "close"]}
    w = pd.DataFrame({"A": [1.0, 1.0, 0.0, 0.0]}, index=idx)
    r = portfolio_returns(panel, w, cost_bps=10)
    assert r["cost"].sum() == pytest.approx(2 * 0.001)        # in and out, 10 bp each


def test_weights_capped_at_fully_invested():
    idx = pd.bdate_range("2020-01-01", periods=3)
    o = pd.DataFrame({"A": [1.0] * 3, "B": [1.0] * 3}, index=idx)
    panel = {k: o for k in ["open", "high", "low", "close"]}
    w = pd.DataFrame({"A": [0.8] * 3, "B": [0.8] * 3}, index=idx)
    assert portfolio_returns(panel, w, 0)["exposure"].max() <= 1.0 + 1e-12


def test_stateful_entries_exit_and_time_stop():
    idx = pd.RangeIndex(8)
    e = pd.DataFrame({"A": [0, 1, 0, 0, 0, 0, 0, 0]}, index=idx).astype(bool)
    x = pd.DataFrame({"A": [0, 0, 0, 1, 0, 0, 0, 0]}, index=idx).astype(bool)
    assert stateful_entries(e, x)["A"].tolist() == [0, 1, 1, 0, 0, 0, 0, 0]
    never = x & False
    assert stateful_entries(e, never, max_hold=2)["A"].tolist() == [0, 1, 1, 0, 0, 0, 0, 0]


@pytest.mark.parametrize("cand", ps.CANDIDATES, ids=lambda c: c.name)
def test_no_look_ahead(cand, etf, stocks):
    """Weights up to a date must not change when later bars are removed."""
    panel = etf if cand.universe == "etf" else stocks
    params = cand.param_sets()[0]
    full = cand.fn(panel, **params)
    cut = panel["close"].index[1800]
    short = {k: v.loc[:cut] for k, v in panel.items()}
    part = cand.fn(short, **params)
    # the last few weeks can differ only through the calendar (is today the last trading day of
    # the month?), which is known in advance; compare up to a month before the cut
    upto = panel["close"].index[1775]
    pd.testing.assert_frame_equal(full.loc[:upto], part.loc[:upto], check_dtype=False)


@pytest.mark.parametrize("cand", ps.CANDIDATES, ids=lambda c: c.name)
def test_weights_long_only_and_bounded(cand, etf, stocks):
    panel = etf if cand.universe == "etf" else stocks
    w = cand.fn(panel, **cand.param_sets()[-1])
    assert (w >= -1e-12).all().all()
    assert (w.sum(axis=1) <= 1 + 1e-9).all()


def test_walk_forward_uses_only_past_years(etf):
    """Changing prices in a test year must not change which setting was picked for that year."""
    cand = next(c for c in ps.CANDIDATES if c.name == "trend_switch")
    a = walk_forward(etf, cand, 2010, 2014, train_start="2005-01-01")
    shocked = {k: v.copy() for k, v in etf.items()}
    later = shocked["close"].index >= pd.Timestamp("2012-01-01")
    for k in ["open", "high", "low", "close"]:
        shocked[k].loc[later] = shocked[k].loc[later] * np.linspace(1, 3, later.sum())[:, None]
    b = walk_forward(shocked, cand, 2010, 2014, train_start="2005-01-01")
    assert a.chosen[2010] == b.chosen[2010] and a.chosen[2011] == b.chosen[2011] and a.chosen[2012] == b.chosen[2012]


def test_candidate_param_sets():
    c = Candidate("x", lambda p, a=1, b=2: None, {"a": [1, 2], "b": [3]}, "etf")
    assert c.param_sets() == [{"a": 1, "b": 3}, {"a": 2, "b": 3}]
