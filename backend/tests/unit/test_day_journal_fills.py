"""Journal P&L uses Alpaca fill prices, not the pre-trade quote."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.models.day_trade import DayTrade
from app.services.trading_engine import broker, day_journal, executor


class _Result:
    def __init__(self, rows): self._rows = rows
    def scalars(self): return self
    def all(self): return self._rows


class _Session:
    def __init__(self, rows): self.rows = rows
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def execute(self, _q): return _Result([r for r in self.rows if r.status == "open"])
    async def commit(self): pass


@pytest.fixture
def env(monkeypatch):
    state = {"positions": [], "first": None, "last": None, "flattened": []}
    monkeypatch.setattr(executor, "is_dry_run", lambda: False)
    monkeypatch.setattr(broker, "get_positions", lambda: state["positions"])
    monkeypatch.setattr(broker, "get_first_fill", lambda s, since, side: state["first"])
    monkeypatch.setattr(broker, "get_last_fill", lambda s, since, side: state["last"])
    monkeypatch.setattr(broker, "flatten_symbol", lambda s: state["flattened"].append(s))

    def run(rows):
        monkeypatch.setattr(day_journal, "AsyncSessionLocal", lambda: _Session(rows))
        asyncio.run(day_journal.reconcile())
    return state, run


def _row(**kw):
    base = dict(ticker="X", qty=10, entry_price=100.0, stop_price=95.0, target_price=110.0,
                entry_time=datetime.now(timezone.utc) - timedelta(minutes=30), status="open", side="long")
    base.update(kw)
    return DayTrade(**base)


def _pos(qty=10, avg=101.0, px=103.0):
    return {"ticker": "X", "contract_symbol": None, "qty": qty, "avg_entry_price": avg, "current_price": px}


def test_open_position_takes_alpaca_avg_entry(env):
    state, run = env
    row = _row()
    state["positions"] = [_pos(avg=101.0)]
    run([row])
    assert row.entry_price == 101.0
    assert row.features["entry_quote"] == 100.0 and row.features["entry_filled"]
    state["positions"] = [_pos(avg=99.0)]          # recorded once, never overwritten
    run([row])
    assert row.entry_price == 101.0


def test_quick_trip_uses_entry_and_exit_fills(env):
    state, run = env
    row = _row()                                   # closed before any pass saw it held
    state["first"] = {"price": 100.5, "type": "market", "filled_at": row.entry_time}
    state["last"] = {"price": 95.2, "type": "stop", "filled_at": row.entry_time + timedelta(minutes=3)}
    run([row])
    assert row.status == "closed" and row.exit_reason == "stop"
    assert row.entry_price == 100.5 and row.exit_price == 95.2
    assert row.pnl == pytest.approx((95.2 - 100.5) * 10)


def test_fallback_flatten_closes_at_fill_with_its_reason(env):
    state, run = env
    row = _row()
    state["positions"] = [_pos(avg=100.0, px=111.0)]   # above target, no broker bracket
    run([row])
    assert state["flattened"] == ["X"] and row.status == "open"
    assert row.features["pending_exit_reason"] == "take_profit"

    state["positions"] = []                            # next pass: the market close filled lower
    state["last"] = {"price": 110.4, "type": "market", "filled_at": datetime.now(timezone.utc)}
    run([row])
    assert row.status == "closed" and row.exit_reason == "take_profit"
    assert row.exit_price == 110.4 and row.pnl == pytest.approx(104.0)


def test_short_entry_fill_and_pnl(env):
    state, run = env
    row = _row(side="short", stop_price=105.0, target_price=90.0)
    state["positions"] = [_pos(qty=-10, avg=99.8, px=99.0)]
    run([row])
    assert row.entry_price == 99.8
    state["positions"] = []
    state["last"] = {"price": 97.0, "type": "limit", "filled_at": datetime.now(timezone.utc)}
    run([row])
    assert row.exit_reason == "take_profit" and row.pnl == pytest.approx((99.8 - 97.0) * 10)
