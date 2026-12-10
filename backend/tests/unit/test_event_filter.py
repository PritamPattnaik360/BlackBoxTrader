"""Economic-event calendar and the `event` entry filter, on fixed dates and times."""
import json
from datetime import date, datetime

import pytest

from app.services import filters, runtime_settings as rs
from app.services.events import econ_calendar as cal
from app.services.filters import base
from app.services.filters.event import event_filter

ET = cal.ET


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def _ctx(now, side="long"):
    return filters.EntryContext("AAPL", side, now, {})


# ── The real calendar file ────────────────────────────────────────────────────

def test_real_calendar_loads_and_is_sorted():
    evs = cal._load().events
    assert len(evs) > 100
    assert list(evs) == sorted(evs, key=lambda e: e.at)
    assert {e.type for e in evs} == {"fomc", "cpi", "jobs", "gdp", "pce"}
    assert all(e.at.tzinfo is not None for e in evs)
    assert cal.covers_until() >= date(2027, 12, 1)


def test_real_calendar_known_dates():
    fomc_2026 = [e.at.date().isoformat() for e in cal._load().events
                 if e.type == "fomc" and e.at.year == 2026]
    assert fomc_2026 == ["2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17",
                         "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09"]
    cpi = cal.events_on(date(2026, 12, 10))
    assert [(e.type, e.at.strftime("%H:%M")) for e in cpi] == [("cpi", "08:30")]
    assert all(e.at.strftime("%H:%M") == "14:00" for e in cal._load().events if e.type == "fomc")


def test_next_events_and_between():
    nxt = cal.next_events(2, now=_at(2026, 12, 9, 15, 0))
    assert nxt[0].type == "cpi" and nxt[0].at.date() == date(2026, 12, 10)
    assert cal.events_between(_at(2026, 12, 9, 0, 0), _at(2026, 12, 9, 14, 0)) == []
    assert [e.type for e in cal.events_between(_at(2026, 12, 9, 0, 0), _at(2026, 12, 9, 14, 1))] == ["fomc"]
    # naive datetimes count as Eastern
    assert cal.events_between(datetime(2026, 12, 9, 13, 59), datetime(2026, 12, 9, 14, 1))[0].type == "fomc"


# ── The filter on real dates ──────────────────────────────────────────────────

@pytest.mark.parametrize("now, flagged", [
    (_at(2026, 12, 9, 10, 0), False),    # FOMC day, morning
    (_at(2026, 12, 9, 13, 29), False),
    (_at(2026, 12, 9, 13, 30), True),    # FOMC from 13:30
    (_at(2026, 12, 9, 15, 45), True),
    (_at(2026, 12, 10, 9, 30), True),    # CPI 08:30: open until 10:30
    (_at(2026, 12, 10, 10, 29), True),
    (_at(2026, 12, 10, 10, 30), False),
    (_at(2026, 12, 11, 9, 45), False),   # quiet day
])
def test_event_filter_windows(now, flagged):
    assert bool(event_filter(_ctx(now))) is flagged


def test_reasons_name_the_release():
    assert event_filter(_ctx(_at(2026, 12, 9, 14, 10))) == "FOMC rate decision + projections at 14:00 ET today"
    assert event_filter(_ctx(_at(2026, 12, 10, 9, 40))) == "CPI (consumer prices) came out at 08:30 ET"


def test_filter_flags_shorts_too():
    assert event_filter(_ctx(_at(2026, 12, 9, 14, 0), side="short"))


# ── Fake calendars: in-session releases, coverage warnings, bad files ─────────

@pytest.fixture
def fake_calendar(tmp_path, monkeypatch):
    def make(events, covers_until="2026-12-31"):
        p = tmp_path / "cal.json"
        p.write_text(json.dumps({"covers_until": covers_until, "events": events}), encoding="utf-8")
        monkeypatch.setattr(cal, "CALENDAR_PATH", p)
        monkeypatch.setattr(cal, "_cache", None)
        monkeypatch.setattr(cal, "_load", lambda path=p, _orig=cal._load: _orig(path))
        return p
    return make


def test_in_session_release_window(fake_calendar):
    fake_calendar([{"date": "2026-06-26", "time": "10:00", "type": "pce", "name": "PCE"}])
    assert not event_filter(_ctx(_at(2026, 6, 26, 9, 29)))
    assert event_filter(_ctx(_at(2026, 6, 26, 9, 30))) == "PCE due at 10:00 ET"
    assert event_filter(_ctx(_at(2026, 6, 26, 10, 59))) == "PCE came out at 10:00 ET"
    assert not event_filter(_ctx(_at(2026, 6, 26, 11, 0)))


def test_two_releases_same_morning(fake_calendar):
    fake_calendar([{"date": "2026-06-25", "time": "08:30", "type": "gdp", "name": "GDP"},
                   {"date": "2026-06-25", "time": "10:00", "type": "pce", "name": "PCE"}])
    assert event_filter(_ctx(_at(2026, 6, 25, 9, 45))) == "GDP came out at 08:30 ET; PCE due at 10:00 ET"


def test_coverage_warning(fake_calendar):
    fake_calendar([{"date": "2026-12-01", "time": "08:30", "type": "cpi", "name": "CPI"}], "2026-12-31")
    assert cal.coverage_warning(date(2026, 11, 30)) is None
    assert "runs out in 29 days" in cal.coverage_warning(date(2026, 12, 2))
    assert "ran out on 2026-12-31" in cal.coverage_warning(date(2027, 1, 5))


def test_coverage_warning_logged_once_a_day(fake_calendar, monkeypatch, caplog):
    fake_calendar([], "2026-12-31")
    monkeypatch.setattr(cal, "_warned_on", None)
    with caplog.at_level("WARNING"):
        for _ in range(3):
            cal.log_coverage_warning(date(2026, 12, 20))
    assert sum("calendar runs out" in r.message for r in caplog.records) == 1


def test_missing_or_broken_file_never_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(cal, "_cache", None)
    assert cal._load(tmp_path / "nope.json").events == ()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert cal._load(bad).events == ()
    monkeypatch.setattr(cal, "_load", lambda path=bad, _orig=cal._load: _orig(path))
    assert event_filter(_ctx(_at(2026, 12, 9, 14, 0))) is None
    assert "empty or missing" in cal.coverage_warning(date(2026, 12, 9))


# ── Wiring ────────────────────────────────────────────────────────────────────

def test_registered_and_editable(monkeypatch):
    monkeypatch.setattr(base, "_REGISTRY", {"event": event_filter})
    monkeypatch.setattr(base, "_configured_mode", lambda name: "log")
    hits, ran = filters.evaluate(_ctx(_at(2026, 12, 9, 14, 5)))
    assert ran == ["event"] and hits[0].name == "event" and hits[0].mode == "log"
    spec = rs.FIELDS["event_filter_mode"]
    assert spec["type"] == "choice" and spec["group"] == "filters"
    assert rs.coerce("event_filter_mode", "Enforce") == "enforce"
    with pytest.raises(ValueError):
        rs.coerce("event_filter_mode", "sometimes")


def test_package_import_registers_event():
    import importlib
    import app.services.filters.event as mod
    saved = dict(base._REGISTRY)
    importlib.reload(mod)
    assert "event" in base._REGISTRY
    base._REGISTRY.clear()
    base._REGISTRY.update(saved)
