"""Earnings dates (Yahoo info, cached daily) and the `earnings` entry filter. No network: _fetch is faked."""
from datetime import date, datetime

import pytest

from app.services import filters, runtime_settings as rs
from app.services.events import earnings as e
from app.services.filters.earnings import earnings_filter

ET = e.ET


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def _r(y, m, d, hh, mm, est=False):
    return e.Report(_at(y, m, d, hh, mm), est)


@pytest.fixture
def yahoo(tmp_path, monkeypatch):
    """Fake Yahoo: tickers map to lists of (datetime, estimate) or an exception. Records each lookup."""
    data: dict = {}
    calls: list[str] = []

    def fake_fetch(ticker):
        calls.append(ticker)
        v = data.get(ticker, [])
        if isinstance(v, Exception):
            raise v
        return {"reports": [[at.isoformat(), est] for at, est in v]}

    monkeypatch.setattr(e, "_fetch", fake_fetch)
    monkeypatch.setattr(e, "CACHE_PATH", tmp_path / "earnings.json")
    monkeypatch.setattr(e, "_mem", None)
    return data, calls


# ── risk_reason: which report times make today an earnings day ───────────────

WED_10AM = _at(2026, 12, 9, 10, 0)     # a Wednesday
MON_10AM = _at(2026, 12, 7, 10, 0)


@pytest.mark.parametrize("report, now, expect", [
    (_r(2026, 12, 8, 16, 0), WED_10AM, "reported after the close (Tue 16:00 ET): today trades on the news"),
    (_r(2026, 12, 9, 7, 0), WED_10AM, "reported before the open (Wed 07:00 ET): today trades on the news"),
    (_r(2026, 12, 9, 16, 5), WED_10AM, "reports after the close today (16:05 ET)"),
    (_r(2026, 12, 9, 12, 0), WED_10AM, "reports during the session today (12:00 ET)"),
    (_r(2026, 12, 4, 16, 0), MON_10AM, "reported after the close (Fri 16:00 ET): today trades on the news"),
    (_r(2026, 12, 9, 16, 0, est=True), WED_10AM, "reports after the close today (16:00 ET) (estimated date)"),
])
def test_flagged(report, now, expect):
    assert e.risk_reason([report], now) == expect


@pytest.mark.parametrize("report, now", [
    (_r(2026, 12, 8, 7, 0), WED_10AM),     # yesterday before the open: yesterday was the gap day
    (_r(2026, 12, 8, 15, 59), WED_10AM),   # yesterday during the session
    (_r(2026, 12, 10, 7, 0), WED_10AM),    # tomorrow
    (_r(2026, 12, 3, 16, 0), MON_10AM),    # last Thursday night; Friday already traded on it
    (_r(2026, 11, 2, 16, 0), WED_10AM),
])
def test_not_flagged(report, now):
    assert e.risk_reason([report], now) is None


def test_two_reasons_joined():
    rs_ = [_r(2026, 12, 8, 16, 0), _r(2026, 12, 9, 16, 0)]
    assert e.risk_reason(rs_, WED_10AM).count(";") == 1


# ── Lookup and cache ──────────────────────────────────────────────────────────

def test_cached_once_a_day_and_saved(yahoo):
    data, calls = yahoo
    data["GME"] = [(_at(2026, 12, 8, 16, 0), False)]
    for _ in range(3):
        got = e.reports("gme", date(2026, 12, 9))
    assert calls == ["GME"] and got == [_r(2026, 12, 8, 16, 0)]
    assert e.CACHE_PATH.exists()
    e._mem = None                                   # restart: read back from the file
    assert e.reports("GME", date(2026, 12, 9)) == got and calls == ["GME"]
    e.reports("GME", date(2026, 12, 10))            # next day: looked up again
    assert calls == ["GME", "GME"]


def test_failure_returns_none_and_retries_after_an_hour(yahoo, monkeypatch):
    data, calls = yahoo
    data["XYZ"] = RuntimeError("rate limited")
    clock = [1_000_000.0]
    monkeypatch.setattr(e.time, "time", lambda: clock[0])
    assert e.reports("XYZ", date(2026, 12, 9)) is None
    clock[0] += 600
    assert e.reports("XYZ", date(2026, 12, 9)) is None and calls == ["XYZ"]
    clock[0] += e.RETRY_AFTER_S
    data["XYZ"] = [(_at(2026, 12, 9, 7, 0), False)]
    assert e.reports("XYZ", date(2026, 12, 9)) == [_r(2026, 12, 9, 7, 0)]
    assert calls == ["XYZ", "XYZ"]


def test_fetch_reads_yahoo_fields(monkeypatch):
    class FakeTicker:
        def __init__(self, t):
            self.info = {"earningsTimestamp": 1765227600,        # 2025-12-08 16:00 ET, confirmed
                         "earningsTimestampStart": 1774296000,   # next, estimated
                         "earningsTimestampEnd": 1774296000,
                         "isEarningsDateEstimate": True}
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", FakeTicker)
    got = e._fetch("GME")["reports"]
    assert len(got) == 2
    assert got[0] == [datetime.fromtimestamp(1765227600, ET).isoformat(), False]
    assert got[1][1] is True
    assert got[0][0].endswith("16:00:00-05:00")


def test_fetch_same_time_in_both_fields_is_confirmed(monkeypatch):
    class FakeTicker:
        def __init__(self, t):
            self.info = {"earningsTimestamp": 1765227600, "earningsTimestampStart": 1765227600,
                         "isEarningsDateEstimate": True}
    import yfinance
    monkeypatch.setattr(yfinance, "Ticker", FakeTicker)
    assert e._fetch("ADBE")["reports"] == [[datetime.fromtimestamp(1765227600, ET).isoformat(), False]]


# ── The filter ────────────────────────────────────────────────────────────────

def _ctx(ticker, now=WED_10AM, side="long"):
    return filters.EntryContext(ticker, side, now, {})


def test_filter(yahoo):
    data, calls = yahoo
    data["GME"] = [(_at(2026, 12, 8, 16, 0), False), (_at(2027, 3, 23, 16, 0), True)]
    data["AAPL"] = [(_at(2026, 11, 2, 16, 0), False)]
    data["BAD"] = RuntimeError("down")
    assert "reported after the close" in earnings_filter(_ctx("GME"))
    assert "reported after the close" in earnings_filter(_ctx("GME", side="short"))
    assert earnings_filter(_ctx("AAPL")) is None
    assert earnings_filter(_ctx("BAD")) is None
    assert earnings_filter(_ctx("NONE")) is None
    assert earnings_filter(_ctx("SPY")) is None and "SPY" not in calls


def test_setting():
    spec = rs.FIELDS["earnings_filter_mode"]
    assert spec["type"] == "choice" and spec["group"] == "filters"
    assert rs.coerce("earnings_filter_mode", "off") == "off"
