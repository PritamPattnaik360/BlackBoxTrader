import numpy as np
import pandas as pd
import pytest

from app.services.backtester import synthetic
from app.services.backtester.indicator_strategies import INDICATOR_STRATEGIES, LIVE_SET, held_mask
from app.services.quant_engine import strategy_signals

NAMES = list(LIVE_SET)


@pytest.fixture(scope="module")
def df():
    return synthetic.make_ohlcv(n=900, seed=7, start="2019-01-02").drop(columns="regime")


def test_live_set_is_registered():
    assert len(NAMES) == 5 and all(n in INDICATOR_STRATEGIES for n in NAMES)


def test_score_is_average_vote_in_range(df):
    r = strategy_signals.compute(df, NAMES)
    assert r["n"] == 5 and set(r["votes"]) == set(NAMES)
    assert -1.0 <= r["score"] <= 1.0
    expected = sum(strategy_signals.VOTE[v] for v in r["votes"].values()) / 5
    assert r["score"] == pytest.approx(expected, abs=1e-4)


def test_short_or_missing_data_scores_zero(df):
    assert strategy_signals.compute(None, NAMES)["score"] == 0.0
    assert strategy_signals.compute(df.iloc[:100], NAMES)["score"] == 0.0
    assert strategy_signals.compute(df, [])["score"] == 0.0


def test_unknown_strategy_is_skipped(df):
    r = strategy_signals.compute(df, NAMES[:2] + ["no_such_strategy"])
    assert r["n"] == 2


@pytest.mark.parametrize("name", NAMES)
def test_live_state_matches_backtest_position(df, name):
    """Walk forward: the live read on each day agrees with where the backtest says it is."""
    strat = INDICATOR_STRATEGIES[name]()
    for end in range(400, 900, 37):
        part = df.iloc[:end]
        state = strategy_signals.strategy_state(strat, part)
        held_now = bool(held_mask(strat, part).iloc[-1])
        if state == "hold":
            assert held_now
        if state == "flat":
            assert not held_now


def test_weights_still_sum_to_one():
    from app.services.strategy.market_bias import with_indicators, with_strategies
    base = {"nlp": 0.3, "momentum": 0.3, "mean_reversion": 0.2, "technical": 0.2}
    w = with_strategies(with_indicators(base, 0.12), 0.15)
    assert sum(w.values()) == pytest.approx(1.0) and w["strategies"] == 0.15
    assert with_strategies(base, 0) == base
