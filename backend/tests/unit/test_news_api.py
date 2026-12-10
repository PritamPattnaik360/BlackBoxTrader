"""News API: /news/market and /news/{ticker}, with every outside call faked."""
import time
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import news
from app.services.events import earnings
from app.services.news import market_monitor as mm

ET = news.ET


def _r(y, m, d, hh, mm_, est=False):
    return earnings.Report(datetime(y, m, d, hh, mm_, tzinfo=ET), est)


@pytest.fixture
def client(monkeypatch):
    state = {"score": -0.12, "recent_mood": -0.3, "shock": False, "shock_reason": None, "headline_count": 40,
             "macro_count": 9, "updated_at": time.time(),
             "top": [{"title": "Fed raises rates", "source": "google", "url": "u", "published_at": 1.0,
                      "score": -0.46, "tags": ["fed_rates"], "macro": ["fed_rates"], "base_weight": 3.0}],
             "latest": []}
    polls = []
    monkeypatch.setattr(mm, "state", lambda: dict(state))
    monkeypatch.setattr(mm, "fresh_state", lambda max_age_s=900: dict(state))
    monkeypatch.setattr(mm, "poll", lambda: polls.append(1) or dict(state))
    monkeypatch.setattr(news, "_watched_tickers", lambda: (["GME", "AAPL", "SPY"], {"GME"}))
    reports = {"GME": [_r(2026, 12, 8, 16, 0)], "AAPL": [_r(2026, 11, 2, 16, 0)]}
    asked = []
    monkeypatch.setattr(earnings, "reports", lambda t, d: asked.append(t) or reports.get(t))
    app = FastAPI()
    app.include_router(news.router)
    return TestClient(app), polls, asked


def test_market(client):
    c, polls, asked = client
    d = c.get("/news/market").json()
    assert d["mood"]["score"] == -0.12 and d["mood"]["stale"] is False and polls == []
    assert d["headlines"][0]["title"] == "Fed raises rates" and "base_weight" not in d["headlines"][0]
    assert set(d["modes"]) == set(news.FILTER_SETTINGS)
    assert "SPY" not in asked                                # ETFs have no earnings
    assert {"today", "upcoming", "warning"} <= set(d["events"])
    c.get("/news/market?refresh=true")
    assert polls == [1]


def test_earnings_rows():
    now = datetime(2026, 12, 9, 10, 0, tzinfo=ET)                        # Wednesday
    found = {"GME": [_r(2026, 12, 8, 16, 0), _r(2027, 3, 23, 16, 0, True)],   # last night; far off
             "ADBE": [_r(2026, 12, 9, 16, 0)],                                  # tonight
             "ORCL": [_r(2026, 12, 14, 16, 0)],                                 # next week
             "AAPL": [_r(2026, 11, 2, 16, 0)],                                  # long past
             "BAD": None}
    rows = news.earnings_rows(found, {"ORCL", "ADBE"}, now)
    assert [(r["ticker"], r["today"]) for r in rows] == [("ADBE", True), ("GME", True), ("ORCL", False)]
    assert rows[0]["held"] and rows[0]["session"] == "after the close"


def test_ticker(client, monkeypatch):
    c, _, _ = client
    monkeypatch.setattr(news, "alpaca_news", lambda t, hours: [
        {"title": f"Analyst downgrades {t} to sell", "source": "alpaca:benzinga", "url": None,
         "published_at": 1.0, "symbols": [t]},
        {"title": f"{t} wins big contract", "source": "alpaca:benzinga", "url": None,
         "published_at": 2.0, "symbols": [t]}])
    from app.services.filters import red_flag
    monkeypatch.setattr(red_flag, "alpaca_news", lambda t, hours=24: news.alpaca_news(t, hours))
    d = c.get("/news/gme").json()
    assert d["ticker"] == "GME" and len(d["headlines"]) == 2
    assert d["headlines"][0]["red_flags"] == ["downgrade"] and d["headlines"][1]["score"] > 0
    assert d["red_flag_reason"].startswith("downgrade:")
    assert d["earnings"][0]["session"] == "after the close"
