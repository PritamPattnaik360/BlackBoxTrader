"""Mean reversion: the half-life test runs on the gap from the 20-day mean, so the score isn't always 0."""
import numpy as np
import pandas as pd

from app.services.quant_engine import mean_reversion as mr


def _walk(n=500, seed=1, drift=0.0004, vol=0.015):
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(drift + vol * rng.standard_normal(n))))


def test_random_walk_prices_get_a_score():
    scores = [mr.compute(_walk(seed=s)) for s in range(30)]
    assert sum(1 for x in scores if x != 0) >= 25
    # the old test on raw prices: half-life far above the 20-day limit
    assert np.median([mr._ou_half_life(_walk(seed=s)) or np.inf for s in range(30)]) > mr.MAX_HALF_LIFE


def test_direction_below_mean_is_positive():
    rng = np.random.default_rng(3)                    # price pulled back toward 100 each day
    x = [100.0]
    for _ in range(400):
        x.append(x[-1] + 0.2 * (100 - x[-1]) + rng.standard_normal())
    base = pd.Series(x)
    dip = pd.concat([base, pd.Series([95.0, 93.0, 91.0])], ignore_index=True)
    pop = pd.concat([base, pd.Series([105.0, 107.0, 109.0])], ignore_index=True)
    assert mr.compute(dip) > 0.5 and mr.compute(pop) < -0.5
    assert -1.0 <= mr.compute(dip) <= 1.0


def test_trending_gap_that_never_closes_is_zero():
    # a steady exponential climb: price sits above its 20-day mean the whole time, the gap doesn't revert
    climb = pd.Series(100 * np.exp(0.01 * np.arange(300)))
    assert mr.compute(climb) == 0.0


def test_short_or_flat_series():
    assert mr.compute(pd.Series([100.0] * 25)) == 0.0
    assert mr.compute(pd.Series([100.0] * 300)) == 0.0
