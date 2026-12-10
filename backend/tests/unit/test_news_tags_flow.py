"""Headline tags travel from the news signal to the journal row (data for later analysis; no weight change)."""
import asyncio

from app.config import settings
from app.services.nlp_engine import aggregator
from app.services.trading_engine import executor, loss_guard
from tests.unit.test_exits_and_shorts import _signal, fake_broker, swing_ready  # noqa: F401


def test_generate_signal_collects_tags(monkeypatch):
    async def fake_fetch(ticker):
        return [{"title": "XYZ beats estimates and raises full-year guidance", "source": "alpaca:benzinga",
                 "published_at": 1.0},
                {"title": "Analyst downgrades XYZ to neutral", "source": "alpaca:benzinga", "published_at": 1.0},
                {"title": "XYZ to present at conference", "source": "alpaca:benzinga", "published_at": 1.0}]
    monkeypatch.setattr(aggregator, "fetch_news", fake_fetch)
    sig = asyncio.run(aggregator.generate_signal("XYZ"))
    assert {"earnings_beat", "guidance_raise", "downgrade"} <= set(sig.news_tags)
    assert sig.news_tags == sorted(sig.news_tags)
    assert sig.raw_headlines[1]["tags"] == ["downgrade"] and sig.raw_headlines[2]["tags"] == []


def test_signal_without_tags_still_builds():
    assert _signal("BUY").news_tags == []


def test_journal_row_gets_news_tags(fake_broker, swing_ready, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "day_trade_min_score", 0.30)
    monkeypatch.setattr(settings, "day_trade_min_vwap", 0.35)
    monkeypatch.setattr(executor, "_pattern_block_reason", lambda now: None)

    async def no_stops():
        return []
    monkeypatch.setattr(loss_guard, "recent_stops", no_stops)
    calls, _ = fake_broker
    sig = _signal("BUY", "NVDA")
    sig.news_tags = ["mna", "upgrade"]
    res = asyncio.run(executor.execute_signal(sig, 0, 100_000, style="day", quant_score=0.5, vwap_score=0.5))
    assert res["action"] == "submitted"
    assert calls["journal"][0][1]["features"]["news_tags"] == ["mna", "upgrade"]
