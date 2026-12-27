"""Pausing entries blocks every new position and none of the exits."""
import asyncio
from datetime import datetime, timezone

import pytest

from app.config import settings
from app.services import runtime_settings
from app.services.nlp_engine.aggregator import CompositeSignal
from app.services.trading_engine import broker, executor


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(settings, "entries_paused", True)
    monkeypatch.setattr(executor.portfolio_limits, "is_halted", lambda equity: False)
    monkeypatch.setattr(executor, "get_snapshot", lambda t: {"price": 100.0})

    def call(direction, held, style="swing"):
        monkeypatch.setattr(broker, "get_positions", lambda: held)
        monkeypatch.setattr(executor, "_dry_run", True)
        sig = CompositeSignal(ticker="ABC", composite_score=0.9, confidence=0.9, direction=direction, source_count=1,
                              news_score=0.0, reddit_score=None, raw_headlines=[],
                              created_at=datetime.now(timezone.utc))
        return asyncio.run(executor.execute_signal(sig, 1, 100_000.0, quant_score=0.9, style=style))
    return call


@pytest.mark.parametrize("direction, style", [("BUY", "day"), ("BUY", "swing"), ("SELL", "short")])
def test_no_new_positions(run, direction, style):
    r = run(direction, [], style)
    assert r["action"] == "skip" and "paused" in r["reason"]


@pytest.mark.parametrize("direction, qty", [("SELL", 10), ("BUY", -10)])
def test_exits_still_go_through(run, monkeypatch, direction, qty):
    r = run(direction, [{"ticker": "ABC", "qty": qty, "option_type": None, "avg_entry_price": 90.0,
                         "current_price": 100.0}])
    assert "paused" not in (r["reason"] or "")


def test_adding_to_a_position_is_blocked(run):
    r = run("BUY", [{"ticker": "ABC", "qty": 10, "option_type": None}], "day")
    assert "paused" in r["reason"]


def test_on_the_settings_page():
    assert runtime_settings.FIELDS["entries_paused"]["type"] == "bool"
