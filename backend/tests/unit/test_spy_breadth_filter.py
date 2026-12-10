"""Market internals (SPY vs VWAP, breadth) from fake Alpaca snapshots, and the `spy_breadth` filter."""
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.services import filters, runtime_settings as rs
from app.services.filters import spy_breadth as sb
from app.services.market_data import internals

TODAY = date(2026, 12, 9)
ET = internals.ET


def _snap(open_, last, vwap=None, day=TODAY):
    ts = datetime(day.year, day.month, day.day, 5, 0, tzinfo=timezone.utc)
    return NS(daily_bar=NS(open=open_, vwap=vwap or open_, timestamp=ts), latest_trade=NS(price=last))


def _universe(up: int, down: int) -> dict:
    snaps = {f"U{i}": _snap(100, 101) for i in range(up)}
    snaps.update({f"D{i}": _snap(100, 99) for i in range(down)})
    return snaps


def test_compute_spy_and_breadth():
    snaps = {"SPY": _snap(600, 598.5, vwap=600.0), **_universe(30, 90)}
    d = internals.compute(snaps, TODAY)
    assert d["spy_vs_vwap_pct"] == -0.25 and d["spy_vwap"] == 600.0
    assert d["breadth_pct"] == 25.0 and d["breadth_n"] == 120


def test_compute_skips_stale_and_missing():
    snaps = {"SPY": _snap(600, 610, day=date(2026, 12, 8)), "X": None,
             "Y": NS(daily_bar=None, latest_trade=None), **_universe(60, 39)}
    d = internals.compute(snaps, TODAY)
    assert d["spy_vs_vwap_pct"] is None                    # yesterday's bar
    assert d["breadth_pct"] is None and d["breadth_n"] == 99   # too few stocks to report


@pytest.mark.parametrize("data, expect", [
    ({"spy_vs_vwap_pct": -0.3, "spy_price": 598.2, "spy_vwap": 600.0, "breadth_pct": 55, "breadth_n": 500},
     "SPY -0.30% below its VWAP (598.20 vs 600.00)"),
    ({"spy_vs_vwap_pct": 0.2, "spy_price": 601, "spy_vwap": 600, "breadth_pct": 35, "breadth_n": 500},
     "weak breadth: 35% of 500 stocks above today's open"),
    ({"spy_vs_vwap_pct": 0.2, "spy_price": 601, "spy_vwap": 600, "breadth_pct": 40, "breadth_n": 500}, None),
    ({}, None),
])
def test_reason(data, expect):
    assert sb.reason_from(data) == expect


def test_both_reasons_joined():
    r = sb.reason_from({"spy_vs_vwap_pct": -0.1, "spy_price": 599.4, "spy_vwap": 600, "breadth_pct": 20, "breadth_n": 400})
    assert r.count(";") == 1


def test_filter_longs_only_and_cached(monkeypatch):
    calls = []

    def fake_snapshots(symbols):
        calls.append(len(symbols))
        return {"SPY": _snap(600, 598, vwap=600.0), **_universe(150, 50)}

    monkeypatch.setattr(internals, "_snapshots", fake_snapshots)
    monkeypatch.setattr(internals, "_cache", None)
    from app.services.universe import universe
    monkeypatch.setattr(universe, "get_universe", lambda: ["AAPL", "SPY", "MSFT"])
    now = datetime(2026, 12, 9, 11, 0, tzinfo=ET)
    ctx = filters.EntryContext("AAPL", "long", now, {})
    assert sb.spy_breadth_filter(ctx).startswith("SPY -0.33% below its VWAP")
    assert sb.spy_breadth_filter(ctx) and calls == [3]          # SPY once + 2 stocks; second call cached
    assert sb.spy_breadth_filter(filters.EntryContext("AAPL", "short", now, {})) is None


def test_alpaca_failure_never_flags(monkeypatch):
    def boom(symbols):
        raise OSError("down")
    monkeypatch.setattr(internals, "_snapshots", boom)
    monkeypatch.setattr(internals, "_cache", None)
    assert internals.get() == {}
    assert sb.spy_breadth_filter(filters.EntryContext("AAPL", "long", datetime.now(ET), {})) is None


def test_setting():
    assert rs.FIELDS["spy_breadth_filter_mode"]["type"] == "choice"
