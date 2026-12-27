"""Macro news strategies: publication lags, no look-ahead, and the study's statistics."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.services.backtester import macro_strategies as ms
from app.services.backtester import synthetic
from app.services.market_data import macro_data

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import macro_news_lab as study  # noqa: E402

ALL = [*ms.MACRO_CANDIDATES, ms.CONTROL]


@pytest.fixture(scope="module")
def panel():
    frames = {t: synthetic.make_ohlcv(n=1500, seed=i, start="2005-01-03") for i, t in enumerate(["SPY", "IEF"])}
    p = {k: pd.DataFrame({t: f[k] for t, f in frames.items()}) for k in ["open", "high", "low", "close", "volume"]}
    rng = np.random.default_rng(1)
    idx = p["close"].index
    p["aux"] = pd.DataFrame({n: 50 + rng.normal(size=len(idx)).cumsum() for n in ms.DIRECTION}, index=idx)
    return p


def test_values_are_used_only_once_published():
    s = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-01-03", "2026-01-10"]))   # weeks ending Saturday
    days = pd.date_range("2026-01-05", "2026-01-17")
    known = macro_data.as_known({"claims": s}, days)["claims"]
    assert known.loc[:"2026-01-08"].isna().all()                 # released Thursday Jan 8, usable from the 9th
    assert (known.loc["2026-01-09":"2026-01-15"] == 1.0).all()
    assert (known.loc["2026-01-16":] == 2.0).all()


def test_fred_csv_skips_missing_values():
    s = macro_data.parse_fred_csv(b"observation_date,X\n2026-01-01,.\n2026-01-02,1.5\n2026-01-05,\n")
    assert s.to_dict() == {pd.Timestamp("2026-01-02"): 1.5}


@pytest.mark.parametrize("cand", ALL, ids=lambda c: c.name)
def test_no_look_ahead_and_fully_invested(panel, cand):
    cut = 1100
    for params in cand.param_sets():
        full = cand.fn(panel, **params)
        short = cand.fn({k: v.iloc[:cut] for k, v in panel.items()}, **params)
        pd.testing.assert_frame_equal(full.iloc[:cut], short)
        total = full.sum(axis=1).iloc[300:]
        assert np.allclose(total, 1.0) and (full.values >= 0).all()


def test_guard_needs_both_bad_news_and_a_falling_market(panel):
    w = ms.news_guarded_trend(panel, 126)["SPY"]
    week = ms.first_session_of_week(w.index)
    bad = ~ms.good(panel, "news", 126) & ~ms.above_trend(panel)
    days = week & (np.arange(len(w)) > 300)
    assert (w[days & bad] == 0).all() and (w[days & ~bad] == 1).all()
    assert (days & bad).any() and (days & ~bad).any()


def test_direction_high_claims_are_bad(panel):
    aux = panel["aux"].copy()
    aux["claims"] = np.arange(len(aux), dtype=float)
    assert not ms.good({**panel, "aux": aux}, "claims", 126).iloc[200:].any()


def test_holm_and_placebo():
    assert study.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    rng = np.random.default_rng(0)
    r = np.column_stack([rng.normal(0, 0.01, 1500), np.zeros(1500)])
    perfect = np.column_stack([r[:, 0] > 0, r[:, 0] <= 0]).astype(float)
    assert study.placebo_p(perfect, r, rng) < 0.01
    assert study.placebo_p(np.full((1500, 2), 0.5), r, rng) > 0.5
