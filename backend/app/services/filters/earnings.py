"""
Filter `earnings` (longs and shorts): the stock reported since the last close (today's move is a gap on
the numbers, and stops get blown through), or it reports today. Missing data never flags.
"""
from app.services.events import earnings
from app.services.filters.base import EntryContext, register

NO_EARNINGS = {"SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "TQQQ", "SQQQ", "SPXL", "SPXS", "UVXY", "VXX", "GLD", "TLT"}


@register("earnings")
def earnings_filter(ctx: EntryContext) -> str | None:
    if ctx.ticker.upper() in NO_EARNINGS:
        return None
    rs = earnings.reports(ctx.ticker, ctx.now_et.date())
    if not rs:
        return None
    return earnings.risk_reason(rs, ctx.now_et)
