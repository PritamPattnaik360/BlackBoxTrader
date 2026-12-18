"""Relative volume by time of day (shared by live and replay) and the live Alpaca IEX version."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd

from app.services.market_data import volume_profile as vp
from app.services.quant_engine import intraday

ET = vp.ET


def test_same_stretch_of_day_not_even_spread():
    # Typical day: a heavy open (first 3 bars carry 30% of 78 bars' volume)
    day = np.r_[np.full(3, 1000.0), np.full(75, 93.33)]
    past = [day] * 20
    assert intraday.rvol_by_time_of_day(day[:3], past) == 1.0
    # The old even-spread estimate calls a normal open "in play"
    df = pd.DataFrame({"volume": day[:3]})
    assert intraday._relative_volume(df, float(day.sum())) > 5


def test_rvol_ratio_and_median():
    past = [np.full(78, 100.0)] * 19 + [np.full(78, 10_000.0)]      # one freak day barely moves a median
    assert intraday.rvol_by_time_of_day(np.full(6, 200.0), past) == 2.0


def test_not_enough_history_means_no_boost():
    assert intraday.rvol_by_time_of_day(np.full(6, 500.0), [np.full(78, 100.0)] * 4) == 1.0
    assert intraday.rvol_by_time_of_day([], [np.full(78, 100.0)] * 20) == 1.0
    # half-days shorter than k don't count
    assert intraday.rvol_by_time_of_day(np.full(50, 100.0), [np.full(42, 100.0)] * 20) == 1.0


def test_compute_all_uses_given_rvol():
    df = pd.DataFrame({"open": [10, 10.1, 10.2, 10.3], "high": [10.2, 10.3, 10.4, 10.5],
                       "low": [9.9, 10.0, 10.1, 10.2], "close": [10.1, 10.2, 10.3, 10.4], "volume": [1e9] * 4})
    assert intraday.compute_all(df, avg_daily_vol=1000, rvol=0.8)["rvol"] == 0.8
    assert intraday.compute_all(df, avg_daily_vol=1000)["rvol"] > 100       # old estimate when none given


def _bar(ts_et: datetime, vol: float):
    return NS(timestamp=ts_et.astimezone(timezone.utc), volume=vol)


def test_sessions_and_completed_bars():
    d = datetime(2026, 12, 16, tzinfo=ET)
    bars = [_bar(d.replace(hour=9, minute=25), 5), _bar(d.replace(hour=9, minute=30), 10),
            _bar(d.replace(hour=15, minute=55), 20), _bar(d.replace(hour=16, minute=0), 99)]
    s = vp.sessions(bars)
    assert list(s[d.date()]) == [10.0, 20.0]
    now = d.replace(hour=9, minute=42)
    today = [_bar(d.replace(hour=9, minute=m), 1) for m in (30, 35, 40)]
    assert len(vp.completed(today, now)) == 2          # the 09:40 bar is still forming


def test_live_rvol(monkeypatch):
    monkeypatch.setattr(vp, "_baseline", {})
    monkeypatch.setattr(vp, "_today", {})
    calls = []

    def fake_fetch(ticker, start, end):
        calls.append(start.date())
        if start.date() < datetime(2026, 12, 17).date():          # baseline: 20 sessions of 100 a bar
            out = []
            for i in range(20):
                day = datetime(2026, 11, 18, 9, 30, tzinfo=ET) + timedelta(days=i)
                out += [_bar(day + timedelta(minutes=5 * j), 100) for j in range(78)]
            return out
        t0 = datetime(2026, 12, 17, 9, 30, tzinfo=ET)                 # today: 300 a bar
        return [_bar(t0 + timedelta(minutes=5 * j), 300) for j in range(6)]

    monkeypatch.setattr(vp, "_fetch", fake_fetch)
    now = datetime(2026, 12, 17, 10, 1, tzinfo=ET)
    assert vp.rvol("XYZ", now) == 3.0
    assert vp.rvol("XYZ", now + timedelta(seconds=30)) == 3.0
    assert len(calls) == 2                                  # baseline once, today's bars cached a minute
    vp.rvol("XYZ", now + timedelta(minutes=2))
    assert len(calls) == 3


def test_live_rvol_failure_is_none(monkeypatch):
    monkeypatch.setattr(vp, "_baseline", {})

    def boom(*a):
        raise OSError("down")
    monkeypatch.setattr(vp, "_fetch", boom)
    assert vp.rvol("XYZ", datetime(2026, 12, 17, 10, 0, tzinfo=ET)) is None
