"""
News API: the market news mood, today's economic releases, earnings around held and picked stocks, and
one stock's headlines with their tags. Used by the dashboard's Market news panel.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from fastapi import APIRouter

from app.config import settings
from app.services.events import earnings, econ_calendar
from app.services.filters import event as event_filter
from app.services.filters import red_flag
from app.services.filters.base import EntryContext
from app.services.filters.earnings import NO_EARNINGS
from app.services.news import market_monitor
from app.services.nlp_engine import headline_tags, sentiment
from app.services.nlp_engine.news_fetcher import alpaca_news
from app.services.strategy import market_bias

router = APIRouter(prefix="/news", tags=["news"])

ET = econ_calendar.ET
FILTER_SETTINGS = ("event_filter_mode", "earnings_filter_mode", "red_flag_filter_mode",
                   "news_shock_filter_mode", "spy_breadth_filter_mode", "news_bias_mode")
EARNINGS_AHEAD_DAYS = 7


def _headline(r: dict) -> dict:
    return {k: r.get(k) for k in ("title", "source", "url", "published_at", "score", "tags", "macro")}


def _event(ev: econ_calendar.EconEvent, now: datetime) -> dict:
    start, end = event_filter.window(ev)
    return {**ev.as_dict(), "window_start": start.isoformat(), "window_end": end.isoformat(),
            "active": start <= now < end, "minutes_until": round((ev.at - now).total_seconds() / 60)}


def _watched_tickers() -> tuple[list[str], set[str]]:
    """Held stocks first, then the universe screen's day and swing picks."""
    held: list[str] = []
    try:
        from app.services.trading_engine import broker
        held = [p["ticker"] for p in broker.get_positions() if not p.get("contract_symbol")]
    except Exception:
        pass
    from app.services.universe import universe
    screen = universe.get_cached_screen() or {}
    out = list(dict.fromkeys(held + list(screen.get("day", [])) + list(screen.get("swing", []))))
    return out, set(held)


def earnings_rows(found: dict[str, list | None], held: set[str], now: datetime) -> list[dict]:
    """Reports since the last close and over the next EARNINGS_AHEAD_DAYS days; today's first, held first."""
    since = datetime.combine(earnings.prev_weekday(now.date()), earnings.CLOSE, tzinfo=ET)
    end_of_today = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=ET)
    horizon = now + timedelta(days=EARNINGS_AHEAD_DAYS)
    rows = []
    for t, rs in found.items():
        for r in rs or []:
            if since <= r.at <= horizon:
                rows.append({"ticker": t, "held": t in held, "at": r.at.isoformat(), "session": r.session,
                             "estimate": r.estimate, "today": r.at < end_of_today})
    rows.sort(key=lambda x: (not x["today"], not x["held"], x["at"]))
    return rows


def _earnings_rows(now: datetime) -> list[dict]:
    tickers, held = _watched_tickers()
    tickers = [t for t in tickers if t.upper() not in NO_EARNINGS]
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = dict(zip(tickers, pool.map(lambda t: earnings.reports(t, now.date()), tickers)))
    return earnings_rows(found, held, now)


@router.get("/market")
async def market_news(refresh: bool = False):
    """Market mood + shock, top headlines, today's / upcoming releases, earnings, and filter modes."""
    state = market_monitor.state()
    if refresh or not state:
        state = await asyncio.to_thread(market_monitor.poll)
    now = datetime.now(ET)
    rows = await asyncio.to_thread(_earnings_rows, now)
    bias = market_bias.get_context()
    return {
        "mood": {k: state.get(k) for k in ("score", "recent_mood", "shock", "shock_reason",
                                            "headline_count", "macro_count", "updated_at")}
                | {"stale": market_monitor.fresh_state() is None},
        "headlines": [_headline(r) for r in state.get("top", [])],
        "latest": [_headline(r) for r in state.get("latest", [])],
        "events": {
            "today": [_event(e, now) for e in econ_calendar.events_on(now.date())],
            "upcoming": [_event(e, now) for e in econ_calendar.next_events(6, now)],
            "warning": econ_calendar.coverage_warning(now.date()),
        },
        "earnings": rows,
        "bias_news": {k: bias.get(k) for k in ("bias", "news_score", "news_vote", "news_vote_applied",
                                               "bias_with_news")},
        "modes": {k: getattr(settings, k, "off") for k in FILTER_SETTINGS},
    }


@router.get("/filter-report")
async def filter_report():
    """Per filter: closed day trades it flagged vs not (count, win rate, P&L) and a suggested mode."""
    from app.services.filters.report import MIN_FLAGGED, load_report
    return {"filters": await load_report(), "min_flagged": MIN_FLAGGED,
            "modes": {k: getattr(settings, k, "off") for k in FILTER_SETTINGS}}


@router.get("/{ticker}")
async def ticker_news(ticker: str):
    """One stock's recent Alpaca headlines with scores and tags, its earnings dates and red-flag verdict."""
    ticker = ticker.upper()
    now = datetime.now(ET)
    items = await asyncio.to_thread(alpaca_news, ticker, red_flag.lookback_hours(now))
    reports = await asyncio.to_thread(earnings.reports, ticker, now.date())
    headlines = []
    for i in items:
        tags = headline_tags.tag(i["title"])
        headlines.append({"title": i["title"], "source": i["source"], "url": i.get("url"),
                          "published_at": i["published_at"], "symbols": i.get("symbols", []),
                          "score": round(sentiment.score_text(i["title"]), 3), "tags": sorted(tags),
                          "red_flags": sorted(tags & headline_tags.RED_FLAGS) if red_flag._about(i, ticker) else []})
    return {
        "ticker": ticker,
        "headlines": headlines,
        "earnings": [{"at": r.at.isoformat(), "session": r.session, "estimate": r.estimate} for r in reports or []],
        "earnings_reason": earnings.risk_reason(reports, now) if reports else None,
        "red_flag_reason": await asyncio.to_thread(red_flag.red_flag_filter, EntryContext(ticker, "long", now, {})),
    }
