"""
Filter `news_shock` (long entries only): the market news monitor sees a burst of bad market-wide news
(3+ strongly negative economy headlines in 30 minutes, or the last 30 minutes' mood at -0.5 or lower).
New longs wait until it passes. A monitor that hasn't run in 15 minutes never flags.
"""
from app.services.filters.base import EntryContext, register
from app.services.news import market_monitor


@register("news_shock")
def news_shock_filter(ctx: EntryContext) -> str | None:
    if ctx.side != "long":
        return None
    s = market_monitor.fresh_state()
    if not s or not s.get("shock"):
        return None
    return f"market news shock: {s.get('shock_reason')}"
