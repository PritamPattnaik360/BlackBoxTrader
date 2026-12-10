"""
Scheduled US economic releases that move the whole market: FOMC rate decisions, CPI, the jobs report,
GDP and PCE inflation.

The dates live in data/events/econ_calendar.json, a fixed list copied from the Fed, BLS and BEA
schedules (no API key, nothing fetched at run time). Fill in the next year when the agencies publish
it; `coverage_warning()` starts complaining 30 days before the list runs out.
"""
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
CALENDAR_PATH = Path(__file__).resolve().parents[4] / "data" / "events" / "econ_calendar.json"
WARN_DAYS = 30


@dataclass(frozen=True)
class EconEvent:
    at: datetime          # release time, US Eastern (tz-aware)
    type: str             # fomc | cpi | jobs | gdp | pce
    name: str

    def as_dict(self) -> dict:
        return {"at": self.at.isoformat(), "date": self.at.date().isoformat(),
                "time": self.at.strftime("%H:%M"), "type": self.type, "name": self.name}


@dataclass(frozen=True)
class _Calendar:
    events: tuple[EconEvent, ...]
    covers_until: date | None


_cache: tuple[float, _Calendar] | None = None


def _load(path: Path = CALENDAR_PATH) -> _Calendar:
    """Parsed calendar, re-read only when the file changes. A missing or broken file gives an empty list."""
    global _cache
    try:
        mtime = path.stat().st_mtime
    except OSError:
        logger.warning(f"[EVENTS] calendar file missing: {path}")
        return _Calendar((), None)
    if _cache and _cache[0] == mtime:
        return _cache[1]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        events = []
        for e in raw.get("events", []):
            d = date.fromisoformat(e["date"])
            t = dtime.fromisoformat(e.get("time", "08:30"))
            events.append(EconEvent(datetime.combine(d, t, tzinfo=ET), e["type"], e.get("name", e["type"])))
        events.sort(key=lambda ev: ev.at)
        until = raw.get("covers_until")
        cal = _Calendar(tuple(events), date.fromisoformat(until) if until else
                        (events[-1].at.date() if events else None))
    except Exception as ex:
        logger.warning(f"[EVENTS] could not read {path.name}: {ex}")
        return _Calendar((), None)
    _cache = (mtime, cal)
    return cal


def events_between(start: datetime, end: datetime) -> list[EconEvent]:
    """Releases with start <= time < end (naive datetimes are taken as US Eastern)."""
    start, end = to_et(start), to_et(end)
    return [e for e in _load().events if start <= e.at < end]


def events_on(day: date) -> list[EconEvent]:
    start = datetime.combine(day, dtime(0), tzinfo=ET)
    return events_between(start, start + timedelta(days=1))


def next_events(n: int = 5, now: datetime | None = None) -> list[EconEvent]:
    now = to_et(now or datetime.now(ET))
    return [e for e in _load().events if e.at >= now][:n]


def covers_until() -> date | None:
    return _load().covers_until


def coverage_warning(today: date | None = None) -> str | None:
    """A message when the list is empty or has under WARN_DAYS days left, else None."""
    today = today or datetime.now(ET).date()
    until = covers_until()
    if until is None:
        return "The economic-event calendar is empty or missing (data/events/econ_calendar.json)."
    left = (until - today).days
    if left < WARN_DAYS:
        when = f"runs out in {left} days ({until})" if left >= 0 else f"ran out on {until}"
        return (f"The economic-event calendar {when}. Add the next year's Fed, BLS and BEA dates "
                f"to data/events/econ_calendar.json.")
    return None


_warned_on: date | None = None


def log_coverage_warning(today: date | None = None) -> str | None:
    """coverage_warning(), logged at most once a day."""
    global _warned_on
    today = today or datetime.now(ET).date()
    msg = coverage_warning(today)
    if msg and _warned_on != today:
        _warned_on = today
        logger.warning(f"[EVENTS] {msg}")
        try:
            from app.services.alerts import notifier
            notifier.notify("Economic calendar needs updating", msg + "\n", key="econ_calendar")
        except Exception as e:
            logger.debug(f"[ALERT] calendar alert not sent: {e}")
    return msg


def to_et(dt: datetime) -> datetime:
    return dt.replace(tzinfo=ET) if dt.tzinfo is None else dt.astimezone(ET)
