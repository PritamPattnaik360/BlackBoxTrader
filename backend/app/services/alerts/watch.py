"""
Alert triggers that need their own checks: new red-flag headlines on held positions (run with the
market news job, every 5 minutes in market hours) and the daily summary email (16:35 ET).
Trade opened / closed, the circuit breaker, a news shock and the calendar warning alert from their own
modules through notifier.notify.
"""
import logging
import time
from datetime import datetime, timedelta, timezone

from app.services.alerts import notifier

logger = logging.getLogger(__name__)

ET = notifier.ET
RED_FLAG_FRESH_S = 30 * 60      # only headlines this new are alerted (the check runs every 5 minutes)


def fmt_money(v: float | None) -> str:
    return "n/a" if v is None else f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"


def held_red_flags(positions: list[dict], news_fn, now: float | None = None) -> list[tuple[str, str, list[str]]]:
    """(ticker, headline, flags) for red-flag headlines under RED_FLAG_FRESH_S old on held stocks."""
    from app.services.filters.red_flag import _about
    from app.services.nlp_engine import headline_tags
    now = now or time.time()
    out = []
    for t in dict.fromkeys(p["ticker"] for p in positions):
        for item in news_fn(t):
            if now - float(item.get("published_at") or 0) > RED_FLAG_FRESH_S or not _about(item, t):
                continue
            flags = headline_tags.red_flags(item["title"])
            if flags:
                out.append((t, item["title"], sorted(flags)))
    return out


def check_held_news() -> int:
    """Blocking. Email new red-flag headlines on held positions. Returns how many were queued."""
    if not notifier.enabled():
        return 0
    from app.services.nlp_engine.news_fetcher import alpaca_news
    from app.services.trading_engine import broker
    try:
        positions = broker.get_positions()
    except Exception as e:
        logger.debug(f"[ALERT] held-news check skipped: {e}")
        return 0
    side = {p["ticker"]: ("short" if p["qty"] < 0 else "long") for p in positions}
    sent = 0
    for t, title, flags in held_red_flags(positions, lambda s: alpaca_news(s, hours=2)):
        sent += notifier.notify(
            f"Red flag on held {t}: {'/'.join(flags)}",
            f"New headline on {t} (you hold it {side.get(t, 'long')}):\n\n  {title}\n\nTags: {', '.join(flags)}",
            key=f"redflag:{t}:{title[:80]}")
    return sent


def summary_text(rows: list, account: dict | None, now_et: datetime) -> tuple[str, str]:
    """(subject, body) of the daily summary from today's journal rows and the account."""
    closed = [r for r in rows if r.status == "closed" and r.pnl is not None]
    still_open = [r for r in rows if r.status == "open"]
    pnl = sum(r.pnl for r in closed)
    wins = sum(1 for r in closed if r.pnl > 0)
    day_change = None
    if account and account.get("last_equity"):
        day_change = account["equity"] - account["last_equity"]

    lines = [f"Day summary for {now_et:%A %d %B %Y}", ""]
    if account:
        lines.append(f"Account equity: ${account['equity']:,.2f}  (today {fmt_money(day_change)})")
    lines.append(f"Day trades closed: {len(closed)}  wins {wins}  losses {len(closed) - wins}  P&L {fmt_money(pnl)}")
    if still_open:
        lines.append(f"Still open: {', '.join(r.ticker for r in still_open)}")
    lines.append("")
    for r in closed:
        lines.append(f"  {r.ticker:6} {r.side or 'long':5} {fmt_money(r.pnl):>11}  {r.exit_reason or ''}")

    flagged: dict[str, list] = {}
    for r in rows:
        for name in ((r.features or {}).get("filters") or {}):
            flagged.setdefault(name, []).append(r)
    lines += ["", "Entry filters (trades each one flagged today):"]
    if not flagged:
        lines.append("  none")
    for name, rs in sorted(flagged.items()):
        fp = sum(r.pnl for r in rs if r.pnl is not None)
        lines.append(f"  {name:12} {len(rs)} flagged, their P&L {fmt_money(fp)}: "
                     f"{', '.join(r.ticker for r in rs)}")
    subject = f"Day summary: {fmt_money(day_change if day_change is not None else pnl)}, {len(closed)} trades"
    return subject, "\n".join(lines) + "\n"


async def send_daily_summary() -> bool:
    """Scheduler job, weekdays 16:35 ET."""
    import asyncio
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.models.day_trade import DayTrade
    from app.services.trading_engine import broker
    if not notifier.enabled():
        return False
    now_et = datetime.now(ET)
    start = datetime.combine(now_et.date(), datetime.min.time(), tzinfo=ET).astimezone(timezone.utc)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(DayTrade).where(
            DayTrade.entry_time >= start, DayTrade.entry_time < start + timedelta(days=1)))).scalars().all()
    try:
        account = await asyncio.to_thread(broker.get_account)
    except Exception:
        account = None
    subject, body = summary_text(list(rows), account, now_et)
    return notifier.notify(subject, body, key="daily_summary", force=True)
