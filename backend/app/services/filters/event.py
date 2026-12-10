"""
Filter `event` (longs and shorts): don't open a day trade while a scheduled economic release is moving
the whole market.

- Releases before the open (CPI, jobs, GDP at 08:30): flagged from the open until 10:30 ET. The first
  hour after them is when the market swings hardest on the number.
- Releases during the session (e.g. PCE at 10:00): flagged from 30 minutes before to 60 minutes after.
- FOMC decision days (statement at 14:00): flagged from 13:30 to the close. The statement and the press
  conference at 14:30 can reverse the day in minutes.
"""
from datetime import datetime, time as dtime, timedelta

from app.services.events import econ_calendar
from app.services.filters.base import EntryContext, register

OPEN = dtime(9, 30)
CLOSE = dtime(16, 0)
PRE_OPEN_UNTIL = dtime(10, 30)
FOMC_FROM = dtime(13, 30)
BEFORE = timedelta(minutes=30)
AFTER = timedelta(minutes=60)


def window(ev: econ_calendar.EconEvent) -> tuple[datetime, datetime]:
    """The stretch of the trading day this release makes risky (US Eastern)."""
    day, tz = ev.at.date(), ev.at.tzinfo
    if ev.type == "fomc":
        return datetime.combine(day, FOMC_FROM, tzinfo=tz), datetime.combine(day, CLOSE, tzinfo=tz)
    if ev.at.time() < OPEN:
        return datetime.combine(day, OPEN, tzinfo=tz), datetime.combine(day, PRE_OPEN_UNTIL, tzinfo=tz)
    return ev.at - BEFORE, ev.at + AFTER


def active_events(now_et: datetime) -> list[econ_calendar.EconEvent]:
    return [ev for ev in econ_calendar.events_on(now_et.date())
            if window(ev)[0] <= econ_calendar.to_et(now_et) < window(ev)[1]]


@register("event")
def event_filter(ctx: EntryContext) -> str | None:
    econ_calendar.log_coverage_warning(ctx.now_et.date())
    hits = active_events(ctx.now_et)
    if not hits:
        return None
    parts = []
    for ev in hits:
        t = ev.at.strftime("%H:%M")
        if ev.type == "fomc":
            parts.append(f"{ev.name} at {t} ET today")
        elif ev.at <= econ_calendar.to_et(ctx.now_et):
            parts.append(f"{ev.name} came out at {t} ET")
        else:
            parts.append(f"{ev.name} due at {t} ET")
    return "; ".join(parts)
