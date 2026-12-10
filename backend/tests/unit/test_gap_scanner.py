"""Pre-market gap + news scanner and how its picks join the day-trade list. Alpaca is faked."""
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.services import runtime_settings as rs
from app.services.universe import gap_scanner as gs
from app.tasks import signal_scan

ET = gs.ET
NOW = datetime(2026, 12, 10, 9, 15, tzinfo=ET)            # Thursday, before the open


def _bar(day: date, close: float):
    return NS(close=close, timestamp=datetime(day.year, day.month, day.day, 5, 0, tzinfo=timezone.utc))


def _snap(price, prev_close, trade_at=datetime(2026, 12, 10, 9, 10, tzinfo=ET), daily_day=date(2026, 12, 9)):
    # before the open, the snapshot's daily bar is still yesterday's
    return NS(latest_trade=NS(price=price, timestamp=trade_at),
              daily_bar=_bar(daily_day, prev_close), previous_daily_bar=_bar(date(2026, 12, 8), prev_close * 0.9))


def test_gaps_against_yesterdays_close():
    snaps = {"UP": _snap(105.0, 100.0), "DOWN": _snap(90.0, 100.0), "FLAT": _snap(101.0, 100.0),
             "CHEAP": _snap(4.5, 4.0), "STALE": _snap(120.0, 100.0, trade_at=datetime(2026, 12, 9, 19, 0, tzinfo=ET)),
             "NONE": None}
    got = gs.gaps(snaps, NOW)
    assert [(g["ticker"], g["gap_pct"]) for g in got] == [("DOWN", -10.0), ("UP", 5.0)]


def test_after_the_open_uses_previous_daily_bar():
    s = _snap(110.0, 100.0, daily_day=date(2026, 12, 10))     # today's bar exists -> prev bar is yesterday
    assert gs._ref_close(s, date(2026, 12, 10)) == 90.0


def test_rank_needs_volume_and_prefers_news():
    cands = [{"ticker": "A", "gap_pct": 9.0}, {"ticker": "B", "gap_pct": -6.0}, {"ticker": "C", "gap_pct": 5.0},
             {"ticker": "D", "gap_pct": 4.0}]
    got = gs.rank(cands, {"A": 100, "B": 5000, "C": 900, "D": 800}, {"B": True, "D": True})
    assert [(r["ticker"], r["rank"]) for r in got] == [("B", 12.0), ("D", 8.0), ("C", 5.0)]
    assert got[0]["news"] and got[0]["pm_volume"] == 5000


def test_rank_keeps_at_most_five():
    cands = [{"ticker": f"T{i}", "gap_pct": 3.0 + i} for i in range(9)]
    assert len(gs.rank(cands, {f"T{i}": 1e6 for i in range(9)}, {})) == gs.MAX_PICKS


@pytest.fixture
def alpaca(monkeypatch):
    monkeypatch.setattr(gs, "_state", {"date": None, "gappers": [], "at": None})
    from app.services.market_data import internals
    from app.services.universe import universe
    from app.services.nlp_engine import news_fetcher
    monkeypatch.setattr(universe, "get_universe", lambda: ["UP", "DOWN", "FLAT"])
    monkeypatch.setattr(internals, "_snapshots", lambda syms: {"UP": _snap(105.0, 100.0), "DOWN": _snap(90.0, 100.0),
                                                              "FLAT": _snap(100.5, 100.0)})
    monkeypatch.setattr(gs, "_premarket_volumes", lambda syms, now: {"UP": 2000, "DOWN": 3000})
    monkeypatch.setattr(news_fetcher, "alpaca_news", lambda t, hours=24: [{"title": "x"}] if t == "UP" else [])


def test_scan_stores_todays_picks(alpaca):
    picks = gs.scan(NOW)
    # UP: 5% x2 (news) = 10, DOWN: 10% x1 = 10; a tie keeps the bigger gap first
    assert [(p["ticker"], p["rank"]) for p in picks] == [("DOWN", 10.0), ("UP", 10.0)]
    assert [p["ticker"] for p in gs.todays_gappers(NOW.date())] == [p["ticker"] for p in picks]
    assert gs.todays_gappers(date(2026, 12, 11)) == []


def test_scan_failure_keeps_earlier_picks(alpaca, monkeypatch):
    gs.scan(NOW)
    from app.services.market_data import internals

    def boom(syms):
        raise OSError("down")
    monkeypatch.setattr(internals, "_snapshots", boom)
    assert len(gs.scan(NOW)) == 2


# ── Joining the day picks ─────────────────────────────────────────────────────

def test_gappers_go_first_without_duplicates():
    assert signal_scan._with_gappers(["AAA", "UP", "BBB"], ["UP", "DOWN"]) == ["UP", "DOWN", "AAA", "BBB"]


def test_late_start_scans_once_before_1030(monkeypatch):
    calls = []
    monkeypatch.setattr(gs, "_state", {"date": None, "gappers": [], "at": None})

    def fake_scan(now):
        calls.append(now)
        gs._state.update(date=now.date(), gappers=[{"ticker": "UP"}])
        return [{"ticker": "UP"}]
    monkeypatch.setattr(gs, "scan", fake_scan)

    class FakeDT(datetime):
        t = datetime(2026, 12, 10, 9, 45, tzinfo=ET)

        @classmethod
        def now(cls, tz=None):
            return cls.t
    monkeypatch.setattr(signal_scan, "datetime", FakeDT)
    assert signal_scan._gappers_today() == ["UP"] and len(calls) == 1
    assert signal_scan._gappers_today() == ["UP"] and len(calls) == 1      # stored; no second scan
    monkeypatch.setattr(gs, "_state", {"date": None, "gappers": [], "at": None})
    FakeDT.t = datetime(2026, 12, 10, 11, 0, tzinfo=ET)
    assert signal_scan._gappers_today() == [] and len(calls) == 1          # too late for a gap scan


def test_setting():
    assert rs.FIELDS["gap_scanner_enabled"]["type"] == "bool"
