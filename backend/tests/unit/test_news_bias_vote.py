"""Market news as a vote in the bull / neutral / bear bias, by news_bias_mode."""
import pandas as pd
import pytest

from app.services import runtime_settings as rs
from app.services.strategy import market_bias as mb


def _flat_market():
    """An uptrend with a recent dip below the 50-day average, VIX 20: score +1 (neutral), one vote from bull."""
    spy = pd.Series([100 + i * 0.1 for i in range(230)] + [123 - i * 0.12 for i in range(30)])
    return spy, pd.Series([20.0])


def test_no_news_score_is_unchanged():
    spy, vix = _flat_market()
    ctx = mb.bias_from_series(spy, vix)
    assert ctx["news_vote"] == 0 and ctx["news_score"] is None and ctx["news_vote_applied"] is False


@pytest.mark.parametrize("news, vote", [(0.3, 1), (0.29, 0), (-0.29, 0), (-0.3, -1), (None, 0)])
def test_vote_thresholds(news, vote):
    assert mb.news_vote(news) == vote


def test_vote_moves_the_score():
    spy, vix = _flat_market()
    base = mb.bias_from_series(spy, vix)
    up = mb.bias_from_series(spy, vix, 0.5)
    down = mb.bias_from_series(spy, vix, -0.5)
    assert up["score"] == base["score"] + 1 and down["score"] == base["score"] - 1
    assert up["news_vote_applied"] and up["news_score"] == 0.5


def test_modes():
    spy, vix = _flat_market()
    base = mb.bias_from_series(spy, vix)
    assert base["bias"] == "neutral" and base["score"] == 1

    off = mb.with_news_vote(spy, vix, mode="off", news_score=0.6)
    assert off["score"] == 1 and off["news_score"] is None

    log = mb.with_news_vote(spy, vix, mode="log", news_score=0.6)
    assert log["bias"] == "neutral" and log["score"] == 1          # not applied
    assert log["news_vote"] == 1 and log["bias_with_news"] == "bull" and log["news_score"] == 0.6
    assert log["news_vote_applied"] is False

    enf = mb.with_news_vote(spy, vix, mode="enforce", news_score=0.6)
    assert enf["bias"] == "bull" and enf["score"] == 2 and enf["news_vote_applied"]


def test_missing_news_is_no_vote(monkeypatch):
    spy, vix = _flat_market()
    monkeypatch.setattr(mb, "_news_score", lambda: None)
    for mode in ("log", "enforce"):
        ctx = mb.with_news_vote(spy, vix, mode=mode)
        assert ctx["score"] == 1 and ctx["news_vote"] == 0 and "bias_with_news" not in ctx


def test_news_score_reads_fresh_monitor_state(monkeypatch):
    from app.services.news import market_monitor
    monkeypatch.setattr(market_monitor, "fresh_state", lambda max_age_s: {"score": -0.42, "headline_count": 30})
    assert mb._news_score() == -0.42
    monkeypatch.setattr(market_monitor, "fresh_state", lambda max_age_s: {"score": 0.0, "headline_count": 0})
    assert mb._news_score() is None
    monkeypatch.setattr(market_monitor, "fresh_state", lambda max_age_s: None)
    assert mb._news_score() is None


def test_setting():
    spec = rs.FIELDS["news_bias_mode"]
    assert spec["type"] == "choice" and spec["group"] == "filters"
    assert rs.coerce("news_bias_mode", "ENFORCE") == "enforce"
