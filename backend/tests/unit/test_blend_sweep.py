"""Blend cash sweep: sizing, when it trades, and room for the monthly orders."""
from datetime import date

import pytest

from app.config import settings
from app.services.blend import live, sweep

DAY = date(2027, 1, 5)
WEIGHTS = {"noise": 0.5, "vol_spy": 0.2, "momentum": 0.3}


def test_target_keeps_a_buffer_and_the_gross_cap():
    assert sweep.target_value(100_000, 80_000, 30_000) == pytest.approx(78_000)
    assert sweep.target_value(100_000, 100_000, 150_000) == pytest.approx(30_000)     # 1.8x cap binds
    assert sweep.target_value(100_000, 1_000, 30_000) == 0


def test_sells_any_excess_but_buys_only_past_the_band():
    assert sweep.should_trade(50_100, 50_000, 100_000, False)
    assert not sweep.should_trade(46_000, 50_000, 100_000, False)
    assert sweep.should_trade(44_000, 50_000, 100_000, False)
    assert sweep.should_trade(46_000, 50_000, 100_000, True)


def test_projection_counts_short_proceeds_as_cash():
    cash, gross = sweep.after_monthly_orders(100_000, WEIGHTS, 1.5, {"A": 0.5, "B": -0.4})
    assert cash == pytest.approx(100_000 - 30_000 - 15_000 + 12_000)
    assert gross == pytest.approx(30_000 + 15_000 + 12_000)


@pytest.fixture
def broker(monkeypatch):
    orders, held = [], {}
    monkeypatch.setattr(settings, "blend_dry_run", False)
    monkeypatch.setattr(settings, "blend_cash_etf", "SGOV")
    monkeypatch.setattr(live.data, "latest_prices", lambda symbols, feed: {s: 100.0 for s in symbols})
    monkeypatch.setattr(live.account, "positions", lambda: dict(held))
    monkeypatch.setattr(live.account, "submit", lambda symbol, qty, **k: orders.append((symbol, qty)))
    return orders, held


def _state(**k):
    return {**live._fresh_state(), "initialized": True, "weights": WEIGHTS, "vol_weight": 0.5,
            "rebalance": {"sent": True, "trade_date": "2026-12-31", "weights": WEIGHTS, "vol_weight": 0.5},
            "momentum": {"sent": True, "fill_date": "2027-01-04", "targets": {}}, **k}


ACCT = {"equity": 100_000.0, "cash": 80_000.0, "gross": 20_000.0}


def test_buys_once_a_day(broker):
    orders, _ = broker
    state = _state()
    live._sweep_cash(state, DAY, ACCT)
    live._sweep_cash(state, DAY, ACCT)
    assert orders == [("SGOV", 780)]


def test_nothing_before_the_first_rebalance(broker):
    live._sweep_cash(_state(initialized=False), DAY, ACCT)
    assert broker[0] == []


def test_rejected_order_is_not_repeated(broker, monkeypatch):
    calls = []

    def reject(*a, **k):
        calls.append(a)
        raise RuntimeError("rejected")
    monkeypatch.setattr(live.account, "submit", reject)
    state = _state()
    with pytest.raises(RuntimeError):
        live._sweep_cash(state, DAY, ACCT)
    live._sweep_cash(state, DAY, ACCT)
    assert len(calls) == 1


def test_holding_counts_as_cash_and_small_gaps_are_left(broker):
    orders, held = broker
    held["SGOV"] = 760
    state = _state(sweep={"date": "2027-01-04", "shares": 760, "monthly_orders": False})
    live._sweep_cash(state, DAY, {"equity": 100_000.0, "cash": 4_000.0, "gross": 96_000.0})
    assert orders == []


def test_makes_room_for_monthly_orders_due_today(broker):
    orders, held = broker
    held["SGOV"] = 780
    due = {"sent": False, "trade_date": DAY.isoformat(), "weights": WEIGHTS, "vol_weight": 1.5}
    state = _state(rebalance=due, sweep={"date": "2027-01-04", "shares": 780, "monthly_orders": False})
    live._sweep_cash(state, DAY, {"equity": 100_000.0, "cash": 2_000.0, "gross": 98_000.0})
    assert orders == [("SGOV", -100)]      # 100k - 30k SPY - 2k buffer = 680 shares
    assert state["sweep"]["monthly_orders"]


def test_momentum_fill_leaves_the_t_bills_alone(broker, monkeypatch):
    orders, held = broker
    held.update({"SGOV": 700, "OLD": 5})
    monkeypatch.setattr(live.account, "shortable", dict)
    live._fill_momentum({"targets": {}}, 30_000)
    assert orders == [("OLD", -5)]
