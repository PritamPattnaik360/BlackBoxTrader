"""The `red_flag` entry filter, with Alpaca news faked."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.services import filters, runtime_settings as rs
from app.services.filters import red_flag as rf

ET = ZoneInfo("America/New_York")
WED = datetime(2026, 12, 9, 10, 0, tzinfo=ET)


@pytest.fixture
def news(monkeypatch):
    feed: dict[str, list[dict]] = {}
    asked: list[tuple] = []

    def fake(symbols, hours=24, limit=30):
        asked.append((symbols, hours))
        return feed.get(symbols, [])

    monkeypatch.setattr(rf, "alpaca_news", fake)
    return feed, asked


def _item(title, symbols=("XYZ",)):
    return {"title": title, "summary": "", "symbols": list(symbols)}


def _ctx(ticker="XYZ", side="long", now=WED):
    return filters.EntryContext(ticker, side, now, {})


def test_flags_long_with_quoted_headline(news):
    feed, _ = news
    feed["XYZ"] = [_item("XYZ Corp announces $200 million public offering of common stock"),
                   _item("XYZ shares rise on new product")]
    assert rf.red_flag_filter(_ctx()) == 'offering: "XYZ Corp announces $200 million public offering of common stock"'


def test_shorts_not_flagged(news):
    feed, asked = news
    feed["XYZ"] = [_item("SEC opens investigation into XYZ accounting")]
    assert rf.red_flag_filter(_ctx(side="short")) is None
    assert asked == []                      # no news call for shorts


def test_clean_news_and_no_news(news):
    feed, _ = news
    feed["XYZ"] = [_item("XYZ beats estimates, raises outlook")]
    assert rf.red_flag_filter(_ctx()) is None
    assert rf.red_flag_filter(_ctx("EMPTY")) is None


def test_roundups_only_count_when_the_headline_names_the_stock(news):
    many = ("XYZ", "AAA", "BBB", "CCC", "DDD")
    feed, _ = news
    feed["XYZ"] = [_item("Analyst downgrades AAA to sell; other movers", many)]
    assert rf.red_flag_filter(_ctx()) is None
    feed["XYZ"].append(_item("Morgan Stanley downgrades XYZ, AAA and BBB", many))
    assert rf.red_flag_filter(_ctx()).startswith('downgrade: "Morgan Stanley downgrades XYZ')
    assert not rf._about(_item("XYZW slides", many), "XYZ")


def test_more_than_one_hit_is_counted(news):
    feed, _ = news
    feed["XYZ"] = [_item("XYZ downgraded to underperform at BofA"),
                   _item("XYZ files for Chapter 11 bankruptcy protection")]
    assert rf.red_flag_filter(_ctx()).endswith("(+1 more)")


@pytest.mark.parametrize("now, hours", [
    (datetime(2026, 12, 9, 10, 0, tzinfo=ET), 26),    # Wed: since Tue 08:00
    (datetime(2026, 12, 7, 10, 0, tzinfo=ET), 74),    # Mon: since Fri 08:00
    (datetime(2026, 12, 8, 7, 0, tzinfo=ET), 24),     # never under a day
])
def test_lookback(news, now, hours):
    assert rf.lookback_hours(now) == hours
    rf.red_flag_filter(_ctx("ABC", now=now))
    assert news[1][-1] == ("ABC", hours)


def test_setting():
    spec = rs.FIELDS["red_flag_filter_mode"]
    assert spec["type"] == "choice" and spec["group"] == "filters"
