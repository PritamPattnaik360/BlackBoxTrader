"""
Filter `spy_breadth` (long entries only): the market underneath isn't helping a long day trade.
  - SPY is below its session VWAP (buyers on average are under water today), or
  - breadth is weak: under 40% of the S&P 500 + growth universe trades above today's open.
Data: one batched Alpaca snapshot call (IEX), cached 5 minutes. Missing data never flags.
"""
from app.services.filters.base import EntryContext, register
from app.services.market_data import internals

WEAK_BREADTH_PCT = 40.0


def reason_from(data: dict) -> str | None:
    parts = []
    gap = data.get("spy_vs_vwap_pct")
    if gap is not None and gap < 0:
        parts.append(f"SPY {gap:+.2f}% below its VWAP ({data['spy_price']:.2f} vs {data['spy_vwap']:.2f})")
    b = data.get("breadth_pct")
    if b is not None and b < WEAK_BREADTH_PCT:
        parts.append(f"weak breadth: {b:.0f}% of {data.get('breadth_n')} stocks above today's open")
    return "; ".join(parts) or None


@register("spy_breadth")
def spy_breadth_filter(ctx: EntryContext) -> str | None:
    if ctx.side != "long":
        return None
    return reason_from(internals.get(ctx.now_et))
