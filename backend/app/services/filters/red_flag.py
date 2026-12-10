"""
Filter `red_flag` (long entries only): the stock has a recent headline the tagger marks as a red flag
(share offering, bankruptcy, investigation, delisting, guidance cut, downgrade, FDA rejection, trading
halt, fraud). Buying into that kind of news is how a day trade gaps through its stop.

Headlines come from Alpaca News (cached 2 minutes) since 08:00 ET on the previous weekday, so a Monday
morning still sees Friday's news. Roundup articles tagged with many stocks only count when the headline
names this one. Shorts aren't flagged: bad news is what a short wants.
"""
import math
import re
from datetime import datetime, time as dtime, timedelta

from app.services.filters.base import EntryContext, register
from app.services.nlp_engine import headline_tags
from app.services.nlp_engine.news_fetcher import alpaca_news

MAX_SYMBOLS = 3          # articles tagged with more stocks than this must name the ticker in the headline
SINCE = dtime(8, 0)


def lookback_hours(now_et: datetime) -> int:
    d = now_et.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    since = datetime.combine(d, SINCE, tzinfo=now_et.tzinfo)
    return max(24, math.ceil((now_et - since).total_seconds() / 3600))


def _about(item: dict, ticker: str) -> bool:
    syms = item.get("symbols") or []
    if syms and len(syms) <= MAX_SYMBOLS:
        return True
    return re.search(rf"(?<![A-Za-z]){re.escape(ticker)}(?![A-Za-z])", item.get("title", "")) is not None


def red_flag_headlines(ticker: str, now_et: datetime) -> list[tuple[str, set[str]]]:
    out = []
    for item in alpaca_news(ticker, hours=lookback_hours(now_et)):
        if not _about(item, ticker):
            continue
        flags = headline_tags.red_flags(item["title"])
        if flags:
            out.append((item["title"], flags))
    return out


@register("red_flag")
def red_flag_filter(ctx: EntryContext) -> str | None:
    if ctx.side != "long":
        return None
    hits = red_flag_headlines(ctx.ticker.upper(), ctx.now_et)
    if not hits:
        return None
    title, flags = hits[0]
    more = f" (+{len(hits) - 1} more)" if len(hits) > 1 else ""
    return f"{'/'.join(sorted(flags))}: \"{title[:140]}\"{more}"
