"""
Pre-market gap + news scanner. At 09:15 and 09:28 ET it looks for stocks in the universe trading 3% or
more away from yesterday's close before the open, with pre-market volume, and ranks them by
gap size x (2 if the stock has news since yesterday afternoon, else 1). Up to 5 go to the front of the
day-trade picks for the session (signal_scan), where every normal entry gate and filter still applies.

Data: one batched Alpaca snapshot call (IEX), one batched 1-minute bar call for the candidates'
pre-market volume, and Alpaca news per candidate. Setting: gap_scanner_enabled.
"""
import logging
from datetime import datetime, time as dtime

from app.services.market_data import internals

logger = logging.getLogger(__name__)

ET = internals.ET
MIN_GAP = 0.03
MIN_PRICE = 5.0
MIN_PM_VOLUME = 500           # shares on IEX (a small slice of all trading) since 04:00 ET
MAX_PICKS = 5
CANDIDATES = 20               # biggest gaps checked for volume and news
PREMARKET_FROM = dtime(4, 0)
NEWS_HOURS = 18

_state: dict = {"date": None, "gappers": [], "at": None}


def _ref_close(snap, today) -> float | None:
    """Yesterday's close: before the open the snapshot's daily bar is still yesterday's."""
    bar, prev = getattr(snap, "daily_bar", None), getattr(snap, "previous_daily_bar", None)
    if bar and bar.timestamp.astimezone(ET).date() < today:
        return float(bar.close)
    return float(prev.close) if prev else None


def gaps(snaps: dict, now_et: datetime) -> list[dict]:
    """Pure: stocks whose latest trade today (since 04:00 ET) is MIN_GAP+ away from yesterday's close."""
    today, start = now_et.date(), datetime.combine(now_et.date(), PREMARKET_FROM, tzinfo=ET)
    out = []
    for sym, snap in snaps.items():
        trade = getattr(snap, "latest_trade", None) if snap else None
        if not trade or trade.timestamp.astimezone(ET) < start or float(trade.price) < MIN_PRICE:
            continue
        ref = _ref_close(snap, today)
        if not ref:
            continue
        g = float(trade.price) / ref - 1
        if abs(g) >= MIN_GAP:
            out.append({"ticker": sym, "gap_pct": round(g * 100, 2), "price": float(trade.price), "prev_close": ref})
    out.sort(key=lambda r: abs(r["gap_pct"]), reverse=True)
    return out


def rank(cands: list[dict], volumes: dict[str, float], has_news: dict[str, bool]) -> list[dict]:
    """Pure: keep candidates with pre-market volume, rank by |gap| x news multiplier, top MAX_PICKS."""
    kept = []
    for c in cands:
        vol = volumes.get(c["ticker"], 0)
        if vol < MIN_PM_VOLUME:
            continue
        news = bool(has_news.get(c["ticker"]))
        kept.append({**c, "pm_volume": int(vol), "news": news, "rank": round(abs(c["gap_pct"]) * (2 if news else 1), 2)})
    kept.sort(key=lambda r: r["rank"], reverse=True)
    return kept[:MAX_PICKS]


def _premarket_volumes(symbols: list[str], now_et: datetime) -> dict[str, float]:
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    start = datetime.combine(now_et.date(), PREMARKET_FROM, tzinfo=ET)
    bars = internals._data_client().get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=TimeFrame.Minute, start=start, end=now_et, feed=DataFeed.IEX))
    return {s: sum(float(b.volume) for b in bl) for s, bl in bars.data.items()}


def scan(now_et: datetime | None = None) -> list[dict]:
    """Blocking. Run the scan, store today's gappers, return them."""
    from app.services.nlp_engine.news_fetcher import alpaca_news
    from app.services.universe import universe
    now_et = now_et or datetime.now(ET)
    try:
        cands = gaps(internals._snapshots(universe.get_universe()), now_et)[:CANDIDATES]
        vols = _premarket_volumes([c["ticker"] for c in cands], now_et) if cands else {}
        news = {c["ticker"]: bool(alpaca_news(c["ticker"], hours=NEWS_HOURS)) for c in cands}
        picks = rank(cands, vols, news)
    except Exception as e:
        logger.warning(f"[GAPS] pre-market scan failed: {e}")
        return _state["gappers"] if _state["date"] == now_et.date() else []
    _state.update(date=now_et.date(), gappers=picks, at=now_et.isoformat(timespec="seconds"))
    logger.info("[GAPS] " + (", ".join(f"{p['ticker']} {p['gap_pct']:+.1f}%{' (news)' if p['news'] else ''}"
                                       for p in picks) or "no stock gapping 3%+ with pre-market volume"))
    return picks


def todays_gappers(today=None) -> list[dict]:
    today = today or datetime.now(ET).date()
    return list(_state["gappers"]) if _state["date"] == today else []


def scan_if_weekday() -> list[dict] | None:
    now = datetime.now(ET)
    return scan(now) if now.weekday() < 5 else None
