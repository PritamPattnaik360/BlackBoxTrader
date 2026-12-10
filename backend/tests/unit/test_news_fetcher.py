"""News sources: Alpaca first, topped up from the old chain without repeating headlines."""
import asyncio

import pytest

from app.services.nlp_engine import news_fetcher as nf


def _item(title, source="alpaca"):
    return {"title": title, "source": source, "published_at": 0.0, "ticker": "X"}


@pytest.fixture
def sources(monkeypatch):
    got = {"alpaca": [], "newsapi": [], "gnews": [], "yf": [], "rss": []}
    called = []

    def make(name):
        async def fetch(ticker):
            called.append(name)
            return list(got[name])
        return fetch
    monkeypatch.setattr(nf, "_fetch_alpaca", make("alpaca"))
    monkeypatch.setattr(nf, "_fetch_newsapi", make("newsapi"))
    monkeypatch.setattr(nf, "_fetch_gnews", make("gnews"))
    monkeypatch.setattr(nf, "_fetch_yfinance_news", make("yf"))
    monkeypatch.setattr(nf, "_fetch_rss", make("rss"))
    return got, called


def test_enough_alpaca_items_skip_the_fallbacks(sources):
    got, called = sources
    got["alpaca"] = [_item(f"Headline {i}") for i in range(nf.MIN_ITEMS)]
    out = asyncio.run(nf.fetch_news("X"))
    assert len(out) == nf.MIN_ITEMS and called == ["alpaca"]


def test_few_alpaca_items_are_topped_up_without_repeats(sources):
    got, called = sources
    got["alpaca"] = [_item("Apple Restores Services Following Brief Outage")]
    got["rss"] = [_item("Apple restores services following brief outage - Reuters", "yahoo-finance"),
                  _item("Apple unveils new chip", "yahoo-finance")]
    out = asyncio.run(nf.fetch_news("X"))
    assert [a["title"] for a in out] == ["Apple Restores Services Following Brief Outage", "Apple unveils new chip"]
    assert called == ["alpaca", "newsapi", "gnews", "yf", "rss"]


def test_first_fallback_with_items_wins(sources):
    got, called = sources
    got["yf"] = [_item("From yfinance", "yfinance")]
    got["rss"] = [_item("From RSS", "rss")]
    out = asyncio.run(nf.fetch_news("X"))
    assert [a["title"] for a in out] == ["From yfinance"] and "rss" not in called


def test_title_normalisation():
    assert nf._norm_title("Stock Soars 10% - MarketBeat") == nf._norm_title("stock soars 10%")


def test_alpaca_news_without_keys_returns_nothing(monkeypatch):
    monkeypatch.setattr(nf.settings, "alpaca_api_key", "")
    assert nf.alpaca_news("AAPL") == []
