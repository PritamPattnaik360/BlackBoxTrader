"""
Live relative volume (RVOL) from Alpaca 5-minute bars on the IEX feed (free plan).

Yahoo's 5-minute volumes don't add up to the real daily volume (NVDA 1.6x too high and AAPL 0.7x too
low on 2026-12-17), so they can't be compared with anything. Here today and the baseline come from the
same feed, so IEX's small share of trading cancels out. The baseline is the same stretch of the day on
the previous RVOL_SESSIONS sessions (quant_engine.intraday.rvol_by_time_of_day).

Baseline bars: one request per stock per day (cached). Today's bars: cached for a minute.
"""
import logging
import threading
from datetime import datetime, timedelta, time as dtime

import numpy as np

from app.services.market_data import internals
from app.services.quant_engine.intraday import RVOL_SESSIONS_DEFAULT, rvol_by_time_of_day

logger = logging.getLogger(__name__)

ET = internals.ET
OPEN, CLOSE = dtime(9, 30), dtime(16, 0)
RVOL_SESSIONS = RVOL_SESSIONS_DEFAULT
BASELINE_DAYS = 35          # calendar days fetched to find RVOL_SESSIONS sessions
TODAY_CACHE_S = 60
BAR = timedelta(minutes=5)

_lock = threading.Lock()
_baseline: dict[str, tuple] = {}     # ticker -> (date, [np.array of session bar volumes])
_today: dict[str, tuple] = {}        # ticker -> (end of the fetched range, bars)


def _fetch(ticker: str, start: datetime, end: datetime) -> list:
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
    res = internals._data_client().get_stock_bars(StockBarsRequest(
        symbol_or_symbols=ticker, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=start, end=end, feed=DataFeed.IEX))
    return list(res.data.get(ticker, []))


def sessions(bars) -> dict:
    """Regular-hours bar volumes per day: {date: np.array}, in time order."""
    out: dict = {}
    for b in sorted(bars, key=lambda b: b.timestamp):
        t = b.timestamp.astimezone(ET)
        if OPEN <= t.time() < CLOSE:
            out.setdefault(t.date(), []).append(float(b.volume))
    return {d: np.array(v) for d, v in out.items()}


def completed(bars, now_et: datetime) -> list:
    """Today's regular-hours bars that have finished (the bar in progress would read low)."""
    return [b for b in sorted(bars, key=lambda b: b.timestamp)
            if b.timestamp.astimezone(ET).time() >= OPEN and b.timestamp + BAR <= now_et]


def rvol(ticker: str, now_et: datetime | None = None) -> float | None:
    """Blocking. RVOL now, or None when Alpaca can't be reached (callers then use 1.0, no boost)."""
    now_et = now_et or datetime.now(ET)
    today = now_et.date()
    try:
        with _lock:
            base = _baseline.get(ticker)
        if not base or base[0] != today:
            start = datetime.combine(today - timedelta(days=BASELINE_DAYS), OPEN, tzinfo=ET)
            per_day = sessions(_fetch(ticker, start, datetime.combine(today, dtime(0), tzinfo=ET)))
            past = [per_day[d] for d in sorted(per_day)][-RVOL_SESSIONS:]
            base = (today, past)
            with _lock:
                _baseline[ticker] = base
        with _lock:
            hit = _today.get(ticker)
        if hit and timedelta(0) <= now_et - hit[0] < timedelta(seconds=TODAY_CACHE_S):
            bars = hit[1]
        else:
            bars = _fetch(ticker, datetime.combine(today, OPEN, tzinfo=ET), now_et)
            with _lock:
                _today[ticker] = (now_et, bars)
        done = completed(bars, now_et)
        return round(rvol_by_time_of_day([float(b.volume) for b in done], base[1]), 3)
    except Exception as e:
        logger.debug(f"RVOL unavailable for {ticker}: {e}")
        return None
