import math

import numpy as np
import pandas as pd

from app.services.adaptive import daily_learner as dl
from app.services.strategy.market_bias import PROFILES


def test_rank_ic_detects_signal_and_ignores_noise():
    rng = np.random.default_rng(0)
    x = pd.Series(rng.normal(size=300))
    good = x * 0.01 + pd.Series(rng.normal(scale=0.01, size=300))
    noise = pd.Series(rng.normal(size=300))
    assert dl.rank_ic(x, good) > 0.4
    assert abs(dl.rank_ic(x, noise)) < 0.2
    assert dl.rank_ic(pd.Series([0.0] * 100), good.iloc[:100]) is None   # constant -> undefined


def test_update_weights_shifts_toward_predictive_components_and_stays_normalised():
    default = PROFILES["bull"].daily_weights
    new = dl.update_weights(default, default, {"momentum": 0.30, "mean_reversion": -0.30})
    assert math.isclose(sum(new.values()), 1.0, abs_tol=1e-3)
    assert new["momentum"] > default["momentum"]
    assert new["mean_reversion"] < default["mean_reversion"]


def test_update_weights_step_is_bounded_and_drift_is_capped():
    default = PROFILES["neutral"].daily_weights
    one_day = dl.update_weights(default, default, {"momentum": 0.9})
    # a single day can't move a weight by more than ~LEARNING_RATE (before renormalising)
    assert one_day["momentum"] <= default["momentum"] * (1 + dl.LEARNING_RATE) * 1.05
    # repeated extreme pressure never exceeds 2x default (after renormalising it can only be smaller/similar)
    w = dict(default)
    for _ in range(60):
        w = dl.update_weights(w, default, {"momentum": 0.9, "nlp": -0.9})
    assert w["momentum"] <= default["momentum"] * dl.MAX_DRIFT[1] * 1.5
    assert w["nlp"] >= default["nlp"] * dl.MAX_DRIFT[0] * 0.5
    assert all(v > 0 for v in w.values())


def test_renormalising_never_raises_a_component_with_negative_or_zero_ic():
    default = PROFILES["neutral"].daily_weights
    comps = [c for c in default if c != "llm" and default[c] > 0]
    winner, loser, *held = comps
    ics = {winner: 0.05, loser: -0.30, **{c: 0.0 for c in held}}
    new = dl.update_weights(default, default, ics)
    assert math.isclose(sum(new.values()), 1.0, abs_tol=1e-3)
    assert new[loser] < default[loser]
    assert all(new[c] <= default[c] + 1e-4 for c in held)
    assert new[winner] > default[winner]


def test_no_positive_ic_leaves_weights_unchanged():
    default = PROFILES["bull"].daily_weights
    comps = [c for c in default if c != "llm" and default[c] > 0]
    new = dl.update_weights(default, default, {c: -0.2 for c in comps})
    assert all(math.isclose(new[c], default[c], abs_tol=1e-3) for c in default)


def _panel(days=10, names=30, beta=0.0, market=None, flip=False, seed=0):
    """Signals for `names` tickers on `days` days. fwd = beta * score + noise + that day's market move."""
    rng = np.random.default_rng(seed)
    rows = []
    for d in range(days):
        m = 0.0 if market is None else market[d]
        b = -beta if (flip and d >= days // 2) else beta
        for i in range(names):
            x = rng.normal()
            rows.append({"day": f"2026-11-{d + 1:02d}", "slice": f"2026-11-{d + 1:02d}",
                         "momentum": x, "fwd": b * x + rng.normal() + m})
    return pd.DataFrame(rows)


def test_daily_ic_finds_a_real_edge():
    st = dl.daily_ic(_panel(beta=0.8), "momentum")
    assert st["days"] == 10 and st["ic"] > 0.3 and st["t"] > dl.MIN_T
    assert dl.evidence_ic(st) == st["ic"]


def test_daily_ic_is_not_fooled_by_market_wide_moves():
    # pooled IC sees a "signal" when big-up days also have high scores; per-day ranking does not
    rng = np.random.default_rng(1)
    market = rng.normal(scale=5.0, size=10)
    df = _panel(market=market, seed=2)
    df["momentum"] = df["momentum"] * 0.1 + df["day"].map(dict(zip(sorted(df["day"].unique()), market)))
    assert dl.rank_ic(df["momentum"], df["fwd"]) > 0.5
    assert dl.evidence_ic(dl.daily_ic(df, "momentum")) == 0.0


def test_daily_ic_needs_both_halves_to_agree():
    st = dl.daily_ic(_panel(days=12, beta=1.0, flip=True), "momentum")
    assert np.sign(st["first"]) != np.sign(st["second"])
    assert dl.evidence_ic(st) == 0.0


def test_daily_ic_needs_enough_days_and_names():
    assert dl.daily_ic(_panel(days=dl.MIN_IC_DAYS - 1, beta=1.0), "momentum") is None
    assert dl.daily_ic(_panel(names=dl.MIN_CROSS - 1, beta=1.0), "momentum") is None


def test_dedupe_keeps_one_daily_signal_per_ticker_day_and_one_intraday_per_hour():
    from datetime import datetime, timezone
    rows = []
    for h in (14, 15, 16):            # 09:xx, 10:xx, 11:xx ET
        for m in (0, 30):
            t = datetime(2026, 11, 2, h, m, tzinfo=timezone.utc)
            rows += [{"ticker": "AAA", "time": t, "mode": "daily", "day": "2026-11-02", "fwd": 0.01},
                     {"ticker": "AAA", "time": t, "mode": "intraday", "day": "2026-11-02", "fwd": 0.01}]
    out = dl._dedupe(pd.DataFrame(rows))
    assert (out["mode"] == "daily").sum() == 1
    assert (out["mode"] == "intraday").sum() == 3


def test_forward_returns_use_only_prices_after_the_signal():
    from datetime import datetime
    closes = pd.Series([100.0, 110.0, 121.0],
                       index=pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"]))
    later = datetime(2026, 11, 10, 18, 0, tzinfo=dl.ET)
    during = {"mode": "daily", "time": datetime(2026, 11, 3, 14, 0, tzinfo=dl.ET)}
    fwd, day = dl._forward_return(during, None, closes, later)
    assert day == "2026-11-03" and math.isclose(fwd, 0.10)        # 110 -> 121, not 100 -> 110
    after = {"mode": "daily", "time": datetime(2026, 11, 2, 16, 30, tzinfo=dl.ET)}
    fwd, day = dl._forward_return(after, None, closes, later)
    assert day == "2026-11-03" and math.isclose(fwd, 0.10)

    idx = pd.date_range("2026-11-03 09:30", periods=4, freq="5min", tz=dl.ET)
    intra = pd.DataFrame({"close": [10.0, 11.0, 12.0, 15.0]}, index=idx)
    sig = {"mode": "intraday", "time": datetime(2026, 11, 3, 9, 40, tzinfo=dl.ET)}
    fwd, _ = dl._forward_return(sig, intra, closes, later)
    assert math.isclose(fwd, 15.0 / 11.0 - 1)      # the 09:40 bar has not finished at 09:40


def test_components_without_ic_keep_their_weight_ratio():
    default = PROFILES["bear"].daily_weights
    new = dl.update_weights(default, default, {})
    assert all(math.isclose(new[c], default[c], abs_tol=1e-3) for c in default)


_DAYS = ["2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08"]


def _t(reason, pnl, held=30, pnl_pct=None, _i=[0]):
    _i[0] += 1
    return {"reason": reason, "pnl": pnl, "held": held, "day": _DAYS[_i[0] % len(_DAYS)],
            "pnl_pct": pnl_pct if pnl_pct is not None else pnl / 1000}


def test_day_params_untouched_without_enough_trades():
    p, notes = dl.tune_day_params(dict(dl.DAY_DEFAULTS), [_t("stop", -10) for _ in range(5)])
    assert p == dl.DAY_DEFAULTS
    assert "skipped" in notes[0]


def test_day_params_widen_stop_when_noise_stops_dominate():
    trades = [_t("stop", -20, held=8) for _ in range(14)] + [_t("take_profit", 40) for _ in range(4)]
    p, _ = dl.tune_day_params(dict(dl.DAY_DEFAULTS), trades)
    assert p["stop_atr"] > dl.DAY_DEFAULTS["stop_atr"]
    assert p["stop_atr"] <= dl.DAY_BOUNDS["stop_atr"][1]


def _scored(low_pnl, high_pnl, n=30):
    """n long trades: the lower-scored half made low_pnl each, the higher-scored half high_pnl."""
    return [dict(_t("eod", low_pnl if i < n // 2 else high_pnl), side="long", score=0.1 + i * 0.01)
            for i in range(n)]


def test_score_bar_rises_when_low_scored_longs_lose_and_respects_bounds():
    params = dict(dl.DAY_DEFAULTS)
    trades = _scored(-30, 10)
    for _ in range(40):
        params, _ = dl.tune_day_params(params, trades)
    assert params["min_intraday_score"] == dl.DAY_BOUNDS["min_intraday_score"][1]


def test_losses_alone_no_longer_ratchet_the_score_bar():
    # every trade lost, but no entry scores: no evidence the bar would help
    params, _ = dl.tune_day_params(dict(dl.DAY_DEFAULTS), [_t("eod", -15) for _ in range(30)])
    assert params["min_intraday_score"] == dl.DAY_DEFAULTS["min_intraday_score"]
    # losing evenly across scores: a higher bar would not pick better trades
    params, _ = dl.tune_day_params(dict(dl.DAY_DEFAULTS), _scored(-15, -15))
    assert params["min_intraday_score"] == dl.DAY_DEFAULTS["min_intraday_score"]


def test_score_bar_comes_down_when_it_is_not_filtering_losers():
    start = dict(dl.DAY_DEFAULTS, min_intraday_score=0.5)
    for low, high in ((20, 10), (-10, -20), (15, 40)):     # low half better, or profitable
        p, notes = dl.tune_day_params(dict(start), _scored(low, high))
        assert p["min_intraday_score"] == 0.45, (low, high, notes)


def test_score_bar_ignores_short_trades():
    shorts = [dict(t, side="short") for t in _scored(-30, 10)]
    p, _ = dl.tune_day_params(dict(dl.DAY_DEFAULTS), shorts)
    assert p["min_intraday_score"] == dl.DAY_DEFAULTS["min_intraday_score"]


def test_learned_params_drift_back_to_defaults_without_trades():
    p = dict(dl.DAY_DEFAULTS, min_intraday_score=0.5, reward_risk=1.2, stop_atr=0.9)
    for _ in range(60):
        p, notes = dl.tune_day_params(p, [_t("eod", 5) for _ in range(3)])
    assert p == dl.DAY_DEFAULTS
    p, notes = dl.tune_day_params(dict(dl.DAY_DEFAULTS, min_intraday_score=0.5), [])
    assert p["min_intraday_score"] == 0.45 and "ease toward defaults" in notes[-1]


def test_day_params_need_several_distinct_days():
    one_day = [dict(_t("eod", 5), day="2026-10-05") for _ in range(30)]
    p, notes = dl.tune_day_params(dict(dl.DAY_DEFAULTS), one_day)
    assert p == dl.DAY_DEFAULTS and "skipped" in notes[0]
