"""
Earnings report times per stock, from Yahoo's quote data (yfinance `Ticker.info`; JSON only, no HTML
scraping, so no lxml needed).

Yahoo gives two times that matter here:
  earningsTimestamp       the latest report, or the next one once it is confirmed (the day after a
                          report it still shows that report)
  earningsTimestampStart  the next report, possibly an estimate (isEarningsDateEstimate)
The hour says the session: before 09:30 ET is "before the open", 16:00 or later is "after the close".

Each stock is looked up at most once a day; results are cached in data/cache/earnings.json so a restart
doesn't repeat the lookups. A failed lookup returns no dates (never blocks a trade) and is retried after
an hour.
"""
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
CACHE_PATH = Path(__file__).resolve().parents[4] / "data" / "cache" / "earnings.json"
RETRY_AFTER_S = 3600
OPEN = dtime(9, 30)
CLOSE = dtime(16, 0)

_FIELDS = ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd")
_lock = threading.Lock()
_mem: dict[str, dict] | None = None


@dataclass(frozen=True)
class Report:
    at: datetime          # US Eastern, tz-aware
    estimate: bool

    @property
    def session(self) -> str:
        t = self.at.time()
        if t < OPEN:
            return "before the open"
        if t >= CLOSE:
            return "after the close"
        return "during the session"


def _fetch(ticker: str) -> dict:
    """One Yahoo lookup -> {"reports": [[iso, estimate], ...]}."""
    import yfinance as yf
    info = yf.Ticker(ticker).info or {}
    estimate_next = bool(info.get("isEarningsDateEstimate"))
    seen: dict[int, bool] = {}
    for f in _FIELDS:
        ts = info.get(f)
        if isinstance(ts, (int, float)) and ts > 10**9:
            ts = int(ts)
            # only the "next" fields can be estimates; earningsTimestamp is a confirmed date
            est = estimate_next and f != "earningsTimestamp"
            seen[ts] = seen.get(ts, True) and est
    return {"reports": [[datetime.fromtimestamp(ts, ET).isoformat(), est] for ts, est in sorted(seen.items())]}


def _cache() -> dict[str, dict]:
    global _mem
    if _mem is None:
        try:
            _mem = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _mem = {}
    return _mem


def _save() -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache(), indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(CACHE_PATH)
    except OSError as e:
        logger.debug(f"[EARNINGS] cache not saved: {e}")


def reports(ticker: str, today: date | None = None) -> list[Report] | None:
    """Known report times for a stock, or None when Yahoo couldn't be reached. Blocking."""
    ticker = ticker.upper()
    today = today or datetime.now(ET).date()
    with _lock:
        entry = _cache().get(ticker)
    fresh = entry and entry.get("day") == today.isoformat() and (
        not entry.get("error") or time.time() - entry.get("ts", 0) < RETRY_AFTER_S)
    if not fresh:
        try:
            entry = {"day": today.isoformat(), "ts": time.time(), **_fetch(ticker)}
        except Exception as e:
            logger.info(f"[EARNINGS] lookup failed for {ticker}: {e}")
            entry = {"day": today.isoformat(), "ts": time.time(), "error": True, "reports": []}
        with _lock:
            _cache()[ticker] = entry
            _save()
    if entry.get("error"):
        return None
    return [Report(datetime.fromisoformat(iso).astimezone(ET), bool(est)) for iso, est in entry["reports"]]


def _prev_weekday(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def risk_reason(rs: list[Report], now_et: datetime) -> str | None:
    """Why trading this stock today is an earnings bet, or None.

    Flags: a report since the previous weekday's close (today's open is a gap on the news), a report
    during today's session, and a report after today's close (positioning ahead of the number)."""
    today = now_et.date()
    last_close = datetime.combine(_prev_weekday(today), CLOSE, tzinfo=ET)
    today_open = datetime.combine(today, OPEN, tzinfo=ET)
    reasons = []
    for r in rs:
        est = " (estimated date)" if r.estimate else ""
        when = r.at.strftime("%a %H:%M")
        if last_close <= r.at < today_open:
            reasons.append(f"reported {r.session} ({when} ET){est}: today trades on the news")
        elif r.at.date() == today and r.at >= today_open:
            reasons.append(f"reports {r.session} today ({r.at:%H:%M} ET){est}")
    return "; ".join(reasons) or None
