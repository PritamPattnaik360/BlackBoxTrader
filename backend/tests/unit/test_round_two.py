"""Round-two strategies: no look-ahead, sane weights, and the significance test."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.services.backtester import portfolio_strategies as ps
from app.services.backtester import round_two as r2
from app.services.backtester import synthetic

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import strategy_round_two as study  # noqa: E402


def _panel(names, seed):
    f = {t: synthetic.make_ohlcv(n=2000, seed=seed + i, start="2005-01-03") for i, t in enumerate(names)}
    return {k: pd.DataFrame({t: x[k] for t, x in f.items()}) for k in ["open", "high", "low", "close", "volume"]}


@pytest.fixture(scope="module")
def panels():
    return {"etf": _panel(ps.ETF_UNIVERSE, 0), "stocks": _panel(ps.STOCKS_2005, 100)}


@pytest.mark.parametrize("cand", r2.ROUND_TWO, ids=lambda c: c.name)
def test_causal_and_long_only(panels, cand):
    panel = panels[cand.universe]
    month = panel["close"].index.to_period("M")
    cut = int(np.flatnonzero(month[1:] != month[:-1])[70]) + 1      # end the short panel on a true month end
    for params in cand.param_sets():
        full = cand.fn(panel, **params)
        short = cand.fn({k: v.iloc[:cut] for k, v in panel.items()}, **params)
        pd.testing.assert_frame_equal(full.iloc[:cut], short)
        assert (full.values >= -1e-12).all() and full.sum(axis=1).max() <= 1 + 1e-9
        assert full.sum(axis=1).iloc[1400:].max() > 0


def test_min_variance_weights():
    w = r2._long_only_min_var(np.diag([1.0, 4.0]))
    assert w == pytest.approx([0.8, 0.2])
    w = r2._long_only_min_var(np.array([[1.0, 1.8], [1.8, 4.0]]))       # the second only adds risk
    assert w == pytest.approx([1.0, 0.0])


def test_sell_in_may_months(panels):
    w = r2.sell_in_may(panels["etf"]).shift(1).iloc[300:]["SPY"]        # held on each day
    assert (w[w.index.month.isin([11, 12, 1, 2, 3, 4])] == 1).all()
    assert (w[w.index.month.isin([5, 6, 7, 8, 9, 10])] == 0).all()


def test_same_month_uses_the_coming_months_past_returns(panels):
    c = panels["stocks"]["close"] * 0 + 100.0
    c.iloc[1500 - 252 + 21:, 0] = 110.0        # one stock's gain falls in last year's window at row 1500
    score = c.shift(252 - 21) / c.shift(252) - 1
    assert score.iloc[1500, 0] == pytest.approx(0.10) and score.iloc[1500, 1] == 0


def test_bootstrap_separates_skill_from_none(monkeypatch):
    monkeypatch.setattr(study, "DRAWS", 300)
    rng = np.random.default_rng(0)
    b = rng.normal(0.0003, 0.01, 3000)
    assert study.bootstrap_p(b + 0.001, b, rng) < 0.02
    assert study.bootstrap_p(b + rng.normal(0, 0.003, 3000), b, rng) > 0.02
