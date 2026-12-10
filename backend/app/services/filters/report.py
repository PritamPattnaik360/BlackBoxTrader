"""
Which entry filters have earned "enforce"? For each filter, closed day trades it ran on are split into the
ones it flagged and the ones it didn't, and compared: count, win rate, total and average P&L.

Suggestion rules:
  - fewer than MIN_FLAGGED flagged trades: keep logging (not enough evidence yet)
  - flagged trades lost money in total AND did worse on average than unflagged ones: enforce
  - otherwise: keep in log mode (skipping them wouldn't have helped)
"""
from dataclasses import dataclass

MIN_FLAGGED = 20


@dataclass(frozen=True)
class Trade:
    ticker: str
    pnl: float
    filters: dict          # name -> reason, for the filters that flagged it
    ran: tuple             # names of the filters that ran on it


def _stats(trades: list[Trade]) -> dict:
    n = len(trades)
    total = sum(t.pnl for t in trades)
    wins = sum(1 for t in trades if t.pnl > 0)
    return {"count": n, "wins": wins, "win_rate": round(wins / n, 3) if n else None,
            "total_pnl": round(total, 2), "avg_pnl": round(total / n, 2) if n else None}


def suggest(flagged: dict, unflagged: dict) -> tuple[str, str]:
    n = flagged["count"]
    if n < MIN_FLAGGED:
        return "keep logging", f"{n} flagged trades so far; {MIN_FLAGGED} needed before deciding"
    worse = unflagged["avg_pnl"] is None or flagged["avg_pnl"] < unflagged["avg_pnl"]
    if flagged["total_pnl"] < 0 and worse:
        return "enforce", (f"flagged trades lost {flagged['total_pnl']:+,.2f} in total "
                           f"(avg {flagged['avg_pnl']:+,.2f} vs {unflagged['avg_pnl'] if unflagged['avg_pnl'] is not None else 'n/a'} unflagged); "
                           f"skipping them would have saved that")
    return "keep in log mode", (f"flagged trades made {flagged['total_pnl']:+,.2f} "
                                f"(avg {flagged['avg_pnl']:+,.2f}); skipping them wouldn't have helped")


def build(trades: list[Trade]) -> list[dict]:
    names = sorted({n for t in trades for n in t.ran} | {n for t in trades for n in t.filters})
    out = []
    for name in names:
        ran = [t for t in trades if name in t.ran or name in t.filters]
        flagged = [t for t in ran if name in t.filters]
        unflagged = [t for t in ran if name not in t.filters]
        fs, us = _stats(flagged), _stats(unflagged)
        action, why = suggest(fs, us)
        out.append({"filter": name, "ran_on": len(ran), "flagged": fs, "unflagged": us,
                    "suggestion": action, "why": why,
                    "examples": [{"ticker": t.ticker, "pnl": t.pnl, "reason": t.filters[name]} for t in flagged[-5:]]})
    return out


def from_rows(rows) -> list[Trade]:
    """DayTrade-like rows (status, pnl, features) -> closed trades with filter data."""
    out = []
    for r in rows:
        f = r.features or {}
        if r.status != "closed" or r.pnl is None or ("filters_ran" not in f and "filters" not in f):
            continue
        out.append(Trade(r.ticker, float(r.pnl), dict(f.get("filters") or {}), tuple(f.get("filters_ran") or ())))
    return out


async def load_report() -> list[dict]:
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.models.day_trade import DayTrade
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(DayTrade).where(DayTrade.status == "closed")
                                 .order_by(DayTrade.entry_time))).scalars().all()
    return build(from_rows(rows))
