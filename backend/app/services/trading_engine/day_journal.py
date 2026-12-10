"""
Day-trade journal.

Every day trade the executor opens is recorded here, and reconcile() (run every
minute) closes the record out — same day, with entry/exit/P&L and the reason:

  take_profit — target hit (bracket leg filled, or price >= target on the fallback path)
  stop        — stop hit
  eod         — flattened before the close
  signal      — closed by a SELL signal / manual order

It also enforces "sell when in profit, same day" on the fallback path where the
broker bracket could not be placed: price at/above target or at/below stop
triggers an immediate flatten.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.models.day_trade import DayTrade

logger = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


async def open_trade(ticker: str, qty: float, entry_price: float, stop_price: float | None,
                     target_price: float | None, bias: str | None, quant_score: float | None,
                     contract_symbol: str | None = None, side: str = "long",
                     features: dict | None = None) -> None:
    try:
        async with AsyncSessionLocal() as db:
            db.add(DayTrade(
                ticker=ticker, contract_symbol=contract_symbol, status="open", qty=qty, side=side,
                entry_price=entry_price, stop_price=stop_price, target_price=target_price,
                bias=bias, quant_score=quant_score, features=features,
            ))
            await db.commit()
        logger.info(f"[DAYTRADE] Logged OPEN {side.upper()} {ticker} x{qty} @ {entry_price:.2f} "
                    f"stop={stop_price} target={target_price}")
    except Exception as e:
        logger.warning(f"Could not journal day trade for {ticker}: {e}")
    flagged = (features or {}).get("filters") or {}
    body = [f"{side.capitalize()} {ticker} x{qty:g} @ {entry_price:.2f}",
            f"Stop {stop_price}  target {target_price}",
            f"Market bias {bias}, quant score {quant_score}"]
    if flagged:
        body += ["", "Entry filters flagged it (log mode, traded anyway):"]
        body += [f"  {k}: {v}" for k, v in flagged.items()]
    _alert(f"Opened {side} {ticker} x{qty:g} @ {entry_price:.2f}", "\n".join(body) + "\n",
           key=f"open:{side}:{ticker}")


def _alert(subject: str, body: str, key: str) -> None:
    try:
        from app.services.alerts import notifier
        notifier.notify(subject, body, key=key)
    except Exception as e:
        logger.debug(f"[ALERT] not sent: {e}")


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


ENTRY_FILL_LOOKBACK = timedelta(minutes=2)   # the row is written just after the entry order is sent


def _is_short(row: DayTrade) -> bool:
    return (getattr(row, "side", None) or "long") == "short"


def _set_feature(row: DayTrade, **kv) -> None:
    # Reassign (not mutate) so SQLAlchemy notices the JSON column changed
    row.features = {**(row.features or {}), **kv}


def _record_entry_fill(row: DayTrade, price: float | None) -> None:
    """Replace the pre-trade quote stored at entry with the real fill price (once)."""
    if not price or (row.features or {}).get("entry_filled"):
        return
    _set_feature(row, entry_filled=True, entry_quote=row.entry_price)
    row.entry_price = price


def _close(row: DayTrade, price: float, reason: str, when: datetime | None = None) -> None:
    when = when or datetime.now(timezone.utc)
    mult = 100 if row.contract_symbol else 1
    sign = -1 if (getattr(row, "side", None) or "long") == "short" else 1   # a short profits when price falls
    row.exit_price = price
    row.exit_time = when
    row.exit_reason = reason
    row.pnl = round(sign * (price - row.entry_price) * row.qty * mult, 2)
    row.pnl_pct = round(sign * (price / row.entry_price - 1), 4) if row.entry_price else None
    row.held_minutes = int((_aware(when) - _aware(row.entry_time)).total_seconds() // 60)
    row.status = "closed"
    logger.info(f"[DAYTRADE] Logged CLOSE {row.ticker} @ {price:.2f} pnl={row.pnl:+.2f} "
                f"({row.pnl_pct:+.2%}) held {row.held_minutes}m — {reason}")
    _alert(f"Closed {row.ticker} {'+' if row.pnl >= 0 else '-'}${abs(row.pnl):,.2f} ({reason})",
           "\n".join([f"{(getattr(row, 'side', None) or 'long').capitalize()} {row.ticker} x{row.qty:g}",
                      f"Entry {row.entry_price:.2f} -> exit {price:.2f}  ({row.pnl_pct:+.2%})",
                      f"P&L {row.pnl:+,.2f}, held {row.held_minutes} min, reason: {reason}"]) + "\n",
           key=f"close:{row.id}:{row.ticker}")


async def reconcile() -> None:
    from app.services.trading_engine import broker, executor
    if executor.is_dry_run():
        return

    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(DayTrade).where(DayTrade.status == "open"))).scalars().all()
        if not rows:
            return
        try:
            positions = await asyncio.to_thread(broker.get_positions)
        except Exception as e:
            logger.debug(f"Day-trade reconcile skipped: {e}")
            return
        held = {(p.get("contract_symbol") or p["ticker"]): p for p in positions}
        now_et = datetime.now(ET)

        for row in rows:
            symbol = row.contract_symbol or row.ticker
            pos = held.get(symbol)

            entry_side = "sell" if _is_short(row) else "buy"
            exit_side = "buy" if _is_short(row) else "sell"   # a short exits (covers) with a BUY

            if pos is not None:
                # Alpaca's average entry price is the real fill (the row was written with the pre-trade quote)
                if abs(pos.get("qty") or 0) == row.qty:
                    _record_entry_fill(row, pos.get("avg_entry_price"))
                # Still open: enforce same-day profit-taking / stop on the fallback path
                px = pos.get("current_price") or 0.0
                reason = None
                if _is_short(row):
                    if row.target_price and px and px <= row.target_price:
                        reason = "take_profit"
                    elif row.stop_price and px >= row.stop_price:
                        reason = "stop"
                elif row.target_price and px >= row.target_price:
                    reason = "take_profit"
                elif row.stop_price and px and px <= row.stop_price:
                    reason = "stop"
                if reason:
                    try:
                        await asyncio.to_thread(broker.flatten_symbol, symbol)
                        # The market close fills after this returns: close the row on the next pass,
                        # at the real fill price, keeping the reason we flattened for
                        _set_feature(row, pending_exit_reason=reason)
                    except Exception as e:
                        logger.error(f"Day-trade flatten failed for {symbol}: {e}")
                continue

            # No longer held → find how it entered and exited
            if not (row.features or {}).get("entry_filled"):   # closed before a reconcile pass saw it
                try:
                    entry = await asyncio.to_thread(broker.get_first_fill, symbol,
                                                    _aware(row.entry_time) - ENTRY_FILL_LOOKBACK, entry_side)
                except Exception:
                    entry = None
                if entry:
                    _record_entry_fill(row, entry["price"])
            try:
                fill = await asyncio.to_thread(broker.get_last_fill, symbol, _aware(row.entry_time), exit_side)
            except Exception:
                fill = None
            if fill:
                kind = fill["type"]
                pending = (row.features or {}).get("pending_exit_reason")
                if pending:
                    reason = pending
                elif kind == "limit":
                    reason = "take_profit"
                elif kind in ("stop", "stop_limit", "trailing_stop"):
                    reason = "stop"
                else:
                    reason = "eod" if now_et.hour == 15 and now_et.minute >= 45 else "signal"
                _close(row, fill["price"], reason, fill["filled_at"])
            else:
                _close(row, row.entry_price, "signal")   # exit fill unknown; avoid inventing P&L
        await db.commit()
