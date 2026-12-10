"""Market news monitor (mood, shock, window, snapshot), the RSS parser and the `news_shock` filter."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services import filters, runtime_settings as rs
from app.services.filters.news_shock import news_shock_filter
from app.services.news import market_monitor as mm
from app.services.nlp_engine import news_fetcher

ET = ZoneInfo("America/New_York")
NOW = 1_800_000_000.0


def _item(title, mins_ago=5, source="google"):
    return {"title": title, "source": source, "published_at": NOW - mins_ago * 60, "symbols": [], "url": None}


@pytest.fixture
def monitor(tmp_path, monkeypatch):
    """Fresh monitor state; `feed` is what the next poll fetches."""
    feed: list[dict] = []
    monkeypatch.setattr(mm, "SNAPSHOT_PATH", tmp_path / "market_news.json")
    monkeypatch.setattr(mm, "_items", {})
    monkeypatch.setattr(mm, "_state", {})
    monkeypatch.setattr(mm, "_loaded", False)
    monkeypatch.setattr(mm, "market_rss", lambda hours=6: [i for i in feed if i["source"] != "alpaca:x"])
    monkeypatch.setattr(mm, "alpaca_news", lambda s, hours=6, limit=50: [i for i in feed if i["source"] == "alpaca:x"])
    return feed


# ── Weights ───────────────────────────────────────────────────────────────────

def test_weights_by_relevance_and_age():
    macro = mm._record(_item("Fed raises interest rates again"))
    market = mm._record(_item("Stocks drift ahead of the holiday"))
    company = mm._record(_item("Acme Corp names new CFO", source="alpaca:x"))
    company_market = mm._record(_item("Acme leads stocks higher", source="alpaca:x"))
    assert (macro["base_weight"], market["base_weight"], company["base_weight"], company_market["base_weight"]) \
        == (mm.MACRO_WEIGHT, 1.0, mm.COMPANY_WEIGHT, 1.0)
    old = dict(market, published_at=NOW - 2 * 3600)
    assert mm._weight(old, NOW) == pytest.approx(0.5 * mm._weight(dict(market, published_at=NOW), NOW))


def test_publisher_suffix_stripped_and_deduped(monitor):
    monitor += [_item("Stocks plunge as yields jump - Reuters"), _item("Stocks plunge as yields jump - CNBC")]
    s = mm.poll(NOW)
    assert s["headline_count"] == 1 and s["top"][0]["title"] == "Stocks plunge as yields jump"


# ── Mood and shock ────────────────────────────────────────────────────────────

def test_mood_follows_weighted_headlines(monitor):
    monitor += [_item("Stocks rally to record highs as inflation cools"),
                _item("Acme Corp shares slump after recall", source="alpaca:x")]
    s = mm.poll(NOW)
    assert s["score"] > 0.3 and not s["shock"]


def test_shock_from_bad_economy_headlines(monitor):
    monitor += [_item("Stocks plunge as Fed signals more rate hikes", 5),
                _item("Recession fears deepen as jobs report collapses, stocks tumble", 10),
                _item("Tariff war escalates; Wall Street plunges", 20)]
    s = mm.poll(NOW)
    assert s["shock"] and "strongly negative economy headlines" in s["shock_reason"]


def test_bad_news_older_than_30_min_is_not_a_shock(monitor):
    monitor += [_item("Stocks plunge as Fed signals more rate hikes", 45),
                _item("Recession fears deepen as stocks tumble", 50),
                _item("Tariff war escalates; Wall Street plunges", 55)]
    s = mm.poll(NOW)
    assert not s["shock"] and s["score"] < -0.3


def test_one_bad_headline_is_not_a_shock(monitor):
    monitor.append(_item("Stocks crash as banks collapse", 3))
    assert not mm.poll(NOW)["shock"]


def test_window_drops_old_headlines_and_snapshot_survives_restart(monitor, monkeypatch):
    monitor += [_item("Stocks rise as inflation cools", 30), _item("Stocks slip on yields", 7 * 60)]
    s = mm.poll(NOW)
    assert s["headline_count"] == 1
    monkeypatch.setattr(mm, "_items", {})
    monkeypatch.setattr(mm, "_state", {})
    monkeypatch.setattr(mm, "_loaded", False)
    assert mm.state()["headline_count"] == 1 and len(mm._items) == 1


def test_in_hours():
    assert mm.in_hours(datetime(2026, 12, 9, 7, 0, tzinfo=ET))
    assert mm.in_hours(datetime(2026, 12, 9, 16, 30, tzinfo=ET))
    assert not mm.in_hours(datetime(2026, 12, 9, 16, 31, tzinfo=ET))
    assert not mm.in_hours(datetime(2026, 12, 12, 10, 0, tzinfo=ET))      # Saturday


# ── RSS parser ────────────────────────────────────────────────────────────────

RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Fed holds rates steady - AP News</title><link>https://x/1</link>
  <pubDate>Wed, 09 Dec 2026 19:35:00 GMT</pubDate></item>
<item><title>Old story</title><pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>No date</title></item>
<item><title></title><pubDate>Wed, 09 Dec 2026 19:35:00 GMT</pubDate></item>
</channel></rss>"""


def test_parse_rss():
    got = news_fetcher.parse_rss(RSS, "google", datetime(2026, 12, 9, tzinfo=timezone.utc))
    assert len(got) == 1
    assert got[0]["title"] == "Fed holds rates steady - AP News" and got[0]["url"] == "https://x/1"
    assert got[0]["published_at"] == datetime(2026, 12, 9, 19, 35, tzinfo=timezone.utc).timestamp()


def test_market_rss_skips_failing_feeds(monkeypatch):
    class Resp:
        content = RSS
        def raise_for_status(self):
            pass

    def fake_get(url, **kw):
        if "cnbc" in url:
            raise OSError("down")
        return Resp()

    monkeypatch.setattr(news_fetcher.httpx, "get", fake_get)
    monkeypatch.setattr(news_fetcher, "_market_rss_cache", {})

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 9, 20, 0, tzinfo=tz)

    monkeypatch.setattr(news_fetcher, "datetime", FakeDT)
    got = news_fetcher.market_rss(6)
    assert [i["source"] for i in got] == ["google"]


# ── news_shock filter ─────────────────────────────────────────────────────────

def _ctx(side="long"):
    return filters.EntryContext("XYZ", side, datetime(2026, 12, 9, 10, 0, tzinfo=ET), {})


def test_filter_uses_fresh_shock_only(monkeypatch):
    state = {"shock": True, "shock_reason": "3 strongly negative economy headlines in 30 min"}
    monkeypatch.setattr(mm, "fresh_state", lambda max_age_s=mm.STALE_AFTER_S: state)
    assert news_shock_filter(_ctx()) == "market news shock: 3 strongly negative economy headlines in 30 min"
    assert news_shock_filter(_ctx("short")) is None
    state["shock"] = False
    assert news_shock_filter(_ctx()) is None
    monkeypatch.setattr(mm, "fresh_state", lambda max_age_s=mm.STALE_AFTER_S: None)
    assert news_shock_filter(_ctx()) is None


def test_fresh_state_ignores_stale(monkeypatch):
    monkeypatch.setattr(mm, "_loaded", True)
    monkeypatch.setattr(mm, "_state", {"shock": True, "updated_at": 0})
    assert mm.fresh_state() is None
    monkeypatch.setattr(mm, "_state", {"shock": True, "updated_at": __import__("time").time()})
    assert mm.fresh_state()["shock"]


def test_setting():
    assert rs.FIELDS["news_shock_filter_mode"]["type"] == "choice"
