"""
Portfolio strategies driven by economy-wide news and macro series (docs/macro_news_study.md).

Same contract as portfolio_strategies.py: a panel in, target weights decided at each close out, using
only what was known by then. panel["aux"] must hold macro_data.as_known() columns: news, epu, claims,
credit. All hold SPY and/or IEF and change position only on the first session of a week.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.services.backtester.walk_forward import Candidate, hold_between_rebalances

RISK, SAFE = "SPY", "IEF"
SMA_DAYS = 200
NEWS_SMOOTH = 20
# +1: a high value is good for stocks, -1: a high value is bad
DIRECTION = {"news": 1, "epu": -1, "claims": -1, "credit": -1}


def first_session_of_week(index: pd.DatetimeIndex) -> pd.Series:
    return pd.Series(index.dayofweek, index=index).diff().fillna(-1) < 0


def above_trend(panel) -> pd.Series:
    c = panel["close"][RISK]
    return c > c.rolling(SMA_DAYS, min_periods=SMA_DAYS).mean()


def good(panel, name: str, lookback: int) -> pd.Series:
    """True while the series is better than its own average over the past `lookback` sessions."""
    s = panel["aux"][name] * DIRECTION[name]
    if name in ("news", "epu"):          # daily and noisy; claims are already a 4-week average
        s = s.rolling(NEWS_SMOOTH, min_periods=NEWS_SMOOTH).mean()
    return s > s.rolling(lookback, min_periods=lookback).mean()


def _split(panel, spy_weight: pd.Series) -> pd.DataFrame:
    c = panel["close"]
    ready = c[RISK].rolling(SMA_DAYS, min_periods=SMA_DAYS).mean().notna()
    w = pd.DataFrame(0.0, index=c.index, columns=c.columns)
    w[RISK] = spy_weight.astype(float).where(ready, 0.0)
    w[SAFE] = (1.0 - w[RISK]).where(ready, 0.0)
    return hold_between_rebalances(w, first_session_of_week(c.index))


def price_trend(panel):
    """Control: the 200-day SPY/IEF switch with no news or macro input."""
    return _split(panel, above_trend(panel))


def news_trend(panel, lookback: int = 252):
    return _split(panel, good(panel, "news", lookback))


def _guarded(panel, name: str, lookback: int):
    """SPY, except while the series is bad and SPY is below its 200-day average."""
    return _split(panel, good(panel, name, lookback) | above_trend(panel))


def news_guarded_trend(panel, lookback: int = 252):
    return _guarded(panel, "news", lookback)


def claims_guarded_trend(panel, lookback: int = 252):
    return _guarded(panel, "claims", lookback)


def credit_guarded_trend(panel, lookback: int = 252):
    return _guarded(panel, "credit", lookback)


def votes(panel, lookback: int = 252) -> pd.DataFrame:
    v = {"trend": above_trend(panel), **{n: good(panel, n, lookback) for n in DIRECTION}}
    return pd.DataFrame(v).astype(float)


def macro_vote(panel, lookback: int = 252):
    return _split(panel, votes(panel, lookback).mean(axis=1))


def macro_vote_vol(panel, target_vol: float = 0.15, vol_days: int = 20):
    rv = panel["close"][RISK].pct_change().rolling(vol_days, min_periods=vol_days).std() * np.sqrt(252)
    return _split(panel, votes(panel, 252).mean(axis=1) * (target_vol / rv).clip(upper=1.0).fillna(0.0))


LOOKBACKS = {"lookback": [126, 252]}
MACRO_CANDIDATES = [
    Candidate("news_trend", news_trend, LOOKBACKS, "etf", "news", "SPY while economic news is above its average"),
    Candidate("news_guarded_trend", news_guarded_trend, LOOKBACKS, "etf", "news",
              "SPY unless news is bad and SPY is below its 200-day average"),
    Candidate("claims_guarded_trend", claims_guarded_trend, LOOKBACKS, "etf", "macro",
              "SPY unless jobless claims are rising and SPY is below its 200-day average"),
    Candidate("credit_guarded_trend", credit_guarded_trend, LOOKBACKS, "etf", "macro",
              "SPY unless credit spreads are wide and SPY is below its 200-day average"),
    Candidate("macro_vote", macro_vote, LOOKBACKS, "etf", "macro", "SPY weight = share of 5 good votes, rest IEF"),
    Candidate("macro_vote_vol", macro_vote_vol, {"target_vol": [0.10, 0.15, 0.20]}, "etf", "macro",
              "macro_vote with SPY also sized to a volatility target"),
]
CONTROL = Candidate("price_trend", price_trend, {}, "etf", "control", "SPY above its 200-day average, else IEF")
