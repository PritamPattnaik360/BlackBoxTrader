"""
Live "strategies" factor: the backtested daily strategies vote on today's daily bar.

Each strategy in ``settings.live_strategies`` (names from backtester.engine.STRATEGIES) is
replayed over the ticker's daily history with the same next-open simulator the backtests
use, including its ATR trailing stop and time stop, so the live read matches the backtest:

  fresh entry   (its buy fired on the last bar, or it entered in the last 3 bars)   +1.0
  holding       (in a position it opened earlier)                                  +0.5
  flat                                                                              0.0
  fresh exit    (its sell fired on the last bar, or it exited / stopped out lately) -1.0

The factor score is the average vote, -1..1. signal_combiner gives it
``settings.strategy_signal_weight`` of the blend (0 = off). It only reads prices: it places
no orders, and the executor's own sizing, stops and paper/live mode are unchanged.
"""
from __future__ import annotations

import logging

import pandas as pd

logger = logging.getLogger(__name__)

FRESH_BARS = 3        # an entry or exit this recent still counts as "fresh"
MIN_BARS = 260        # the longest look-backs are 252 bars (52-week high, 12-1 momentum)
VOTE = {"entry": 1.0, "hold": 0.5, "flat": 0.0, "exit": -1.0}


def _names(names) -> list[str]:
    if names is None:
        from app.config import settings
        names = settings.live_strategies
    if isinstance(names, str):
        names = names.split(",")
    return [n.strip() for n in names if n and n.strip()]


def strategy_state(strategy, df: pd.DataFrame) -> str:
    """entry / hold / flat / exit for one strategy at the last bar of df."""
    from app.services.backtester import engine

    sig = strategy.generate_signals(df).reindex(df.index).fillna(0)
    _, trades = engine._simulate_next_open(
        df, sig, 1_000_000.0, cost=0.0,
        atr_mult=getattr(strategy, "atr_stop_mult", None),
        max_hold=getattr(strategy, "max_hold", None),
    )
    last_sig, last_i = int(sig.iloc[-1]), len(df) - 1
    in_trade = not trades.empty and trades.iloc[-1]["exit_reason"] == "end"
    if in_trade:
        if last_sig == -1:
            return "exit"
        entry_i = df.index.get_loc(trades.iloc[-1]["entry_ts"])
        return "entry" if last_i - entry_i < FRESH_BARS else "hold"
    if last_sig == 1:
        return "entry"
    if not trades.empty and last_i - df.index.get_loc(trades.iloc[-1]["exit_ts"]) < FRESH_BARS:
        return "exit"
    return "flat"


def compute(df: pd.DataFrame | None, names=None) -> dict:
    """Average vote of the live strategies on df (daily OHLCV). Score 0 when data is short."""
    from app.services.backtester import engine

    names = _names(names)
    out = {"score": 0.0, "votes": {}, "n": 0}
    need = {"open", "high", "low", "close", "volume"}
    if df is None or df.empty or not need.issubset(df.columns) or len(df) < MIN_BARS or not names:
        return out
    df = df[["open", "high", "low", "close", "volume"]].astype(float)
    votes = {}
    for name in names:
        cls = engine.STRATEGIES.get(name)
        if cls is None:
            logger.warning(f"live_strategies: unknown strategy {name!r} skipped")
            continue
        try:
            votes[name] = strategy_state(cls(**engine._init_kwargs(cls, {})), df)
        except Exception as e:
            logger.warning(f"live strategy {name} failed: {e}")
    if votes:
        out["score"] = round(sum(VOTE[v] for v in votes.values()) / len(votes), 4)
    out["votes"], out["n"] = votes, len(votes)
    return out
