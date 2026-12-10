"""
Market internals from one batched Alpaca snapshot call (IEX feed, free plan): SPY against its session
VWAP, and breadth = the share of the stock universe (S&P 500 + growth list) trading above today's open.
Cached for 5 minutes; anything missing or not from today is left out.
"""
import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import settings

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
CACHE_S = 300
CHUNK = 200
MIN_STOCKS = 100            # breadth from fewer stocks than this isn't reported

_lock = threading.Lock()
_cache: tuple[float, dict] | None = None
_client = None


def _data_client():
    global _client
    if _client is None:
        from alpaca.data.historical import StockHistoricalDataClient
        _client = StockHistoricalDataClient(settings.alpaca_api_key, settings.alpaca_secret_key)
    return _client


def _snapshots(symbols: list[str]) -> dict:
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockSnapshotRequest
    out: dict = {}
    for i in range(0, len(symbols), CHUNK):
        out.update(_data_client().get_stock_snapshot(
            StockSnapshotRequest(symbol_or_symbols=symbols[i:i + CHUNK], feed=DataFeed.IEX)))
    return out


def _today_bar(snap, today) -> tuple[float, float, float] | None:
    """(open, vwap, last price) for today's session, or None."""
    bar, trade = getattr(snap, "daily_bar", None), getattr(snap, "latest_trade", None)
    if not bar or not trade or not bar.open:
        return None
    if bar.timestamp.astimezone(ET).date() != today:
        return None
    return float(bar.open), float(bar.vwap or 0), float(trade.price)


def compute(snaps: dict, today) -> dict:
    """Pure: SPY vs VWAP and breadth from snapshot objects."""
    out: dict = {"spy_price": None, "spy_vwap": None, "spy_vs_vwap_pct": None,
                 "breadth_pct": None, "breadth_n": 0}
    spy = _today_bar(snaps.get("SPY"), today) if snaps.get("SPY") else None
    if spy and spy[1] > 0:
        out.update(spy_price=spy[2], spy_vwap=round(spy[1], 2),
                   spy_vs_vwap_pct=round((spy[2] / spy[1] - 1) * 100, 3))
    bars = [b for s, v in snaps.items() if s != "SPY" and v and (b := _today_bar(v, today))]
    if len(bars) >= MIN_STOCKS:
        out["breadth_pct"] = round(100 * sum(1 for o, _, p in bars if p > o) / len(bars), 1)
    out["breadth_n"] = len(bars)
    return out


def get(now_et: datetime | None = None) -> dict:
    """Blocking. Cached market internals; {} when Alpaca can't be reached."""
    global _cache
    with _lock:
        if _cache and time.time() - _cache[0] < CACHE_S:
            return _cache[1]
    now_et = now_et or datetime.now(ET)
    try:
        from app.services.universe import universe
        symbols = ["SPY"] + [s for s in universe.get_universe() if s != "SPY"]
        data = compute(_snapshots(symbols), now_et.date())
        data["at"] = time.time()
    except Exception as e:
        logger.info(f"[INTERNALS] snapshot failed: {e}")
        return {}
    with _lock:
        _cache = (time.time(), data)
    return data
