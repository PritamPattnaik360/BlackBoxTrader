import numpy as np
import pandas as pd
import pytest

from app.services.backtester import engine, synthetic
from app.services.backtester.indicator_strategies import INDICATOR_STRATEGIES, RegimeIndicatorStrategy
from app.services.backtester.strategy import RegimeAdaptiveStrategy


@pytest.fixture(autouse=True)
def offline_bias(monkeypatch):
    """regime strategies fetch SPY/VIX from Yahoo; use a date-only bias so tests stay offline and causal."""
    def fake(index):
        labels = np.array(["bull", "neutral", "bear"])
        return pd.Series(labels[(index.month.values // 4) % 3], index=index)
    monkeypatch.setattr(RegimeAdaptiveStrategy, "bias_series", staticmethod(fake))


def _df(n=300):
    idx = pd.bdate_range("2021-01-01", periods=n)
    close = 100 * 1.001 ** np.arange(n)
    return pd.DataFrame({"open": close * 0.999, "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": 1e6}, index=idx)


@pytest.fixture(scope="module")
def universe():
    return {f"S{i}": synthetic.make_ohlcv(n=1500, seed=i, start="2016-01-04") for i in range(3)}


@pytest.mark.parametrize("name", list(INDICATOR_STRATEGIES))
def test_every_new_strategy_backtests_cleanly(universe, name):
    r = engine.run_backtest(list(universe), "2017-06-01", "2021-12-31", 30_000, name, {},
                            loader=synthetic.loader_for(universe))
    assert "error" not in r
    assert r["equity_curve"] and np.isfinite(r["sharpe"])
    assert all(t["entry_ts"] >= "2017-06-01" for t in r["trade_log"])   # nothing traded during warm-up


@pytest.mark.parametrize("name", list(INDICATOR_STRATEGIES))
def test_signals_are_causal(universe, name):
    df = universe["S0"].drop(columns="regime")
    strat = engine.STRATEGIES[name]()
    full = strat.generate_signals(df)
    part = strat.generate_signals(df.iloc[:900])
    pd.testing.assert_series_equal(full.iloc[:900], part, check_names=False)


def test_next_open_fill_pays_costs():
    df = _df()
    sig = pd.Series(0, index=df.index)
    sig.iloc[10] = 1
    sig.iloc[20] = -1
    eq, tr = engine._simulate_next_open(df, sig, 10_000, cost=0.001)
    t = tr.iloc[0]
    assert t["entry"] == pytest.approx(df["open"].iloc[11] * 1.001)
    assert t["exit"] == pytest.approx(df["open"].iloc[21] * 0.999)
    assert t["exit_reason"] == "signal" and eq.iloc[-1] == pytest.approx(eq.iloc[21])


def test_atr_stop_and_time_stop():
    df = _df()
    df.iloc[30, df.columns.get_loc("low")] = df["close"].iloc[30] * 0.80   # a flush through any stop
    sig = pd.Series(0, index=df.index)
    sig.iloc[10] = 1
    _, tr = engine._simulate_next_open(df, sig, 10_000, cost=0.0, atr_mult=2.0)
    assert tr.iloc[0]["exit_reason"] == "stop" and tr.iloc[0]["exit_ts"] == df.index[30]

    _, tr = engine._simulate_next_open(df, sig, 10_000, cost=0.0, max_hold=5)
    assert tr.iloc[0]["exit_reason"] == "time" and tr.iloc[0]["bars_held"] == 5


def test_no_signal_means_flat_equity():
    df = _df()
    eq, tr = engine._simulate_next_open(df, pd.Series(0, index=df.index), 10_000)
    assert tr.empty and (eq == 10_000).all()


def test_buy_and_hold_tracks_the_stock(universe):
    load = synthetic.loader_for(universe)
    r = engine.run_backtest(["S1"], "2017-06-01", "2021-12-31", 10_000, "buy_and_hold", {"cost_bps": 0}, loader=load)
    df = universe["S1"].loc["2017-06-01":"2021-12-31"]
    stock = df["close"].iloc[-1] / df["open"].iloc[1] - 1   # first close signals, next open fills
    assert r["total_trades"] == 1
    assert r["total_return"] == pytest.approx(0.95 * stock, abs=0.005)   # 95% invested


def test_regime_indicator_filter_only_drops_or_shortens_trades(universe):
    df = universe["S1"].drop(columns="regime")
    base = RegimeAdaptiveStrategy().generate_signals(df).reindex(df.index).fillna(0)
    filt = RegimeIndicatorStrategy().generate_signals(df)
    assert (filt == 1).sum() > 0
    assert set(filt.index[filt == 1]) <= set(base.index[base == 1])   # never a new entry
    loose = RegimeIndicatorStrategy(veto=-2.0, exit_score=-2.0).generate_signals(df)
    assert (loose == 1).sum() >= (filt == 1).sum()   # a looser filter keeps at least as many trades
