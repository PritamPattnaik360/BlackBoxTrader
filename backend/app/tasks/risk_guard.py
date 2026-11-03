"""
Risk guard — runs every settings.risk_guard_interval seconds.

1. Feeds equity + SPY's daily move into the circuit breaker (portfolio_limits).
2. While the breaker is tripped and flatten_on_halt is on, liquidates everything.
3. Hard per-position stop: closes any single position down more than
   position_max_loss_pct (option_max_loss_pct for options) — a backstop for
   positions whose broker-side stop is missing, gapped through, or never existed
   (options carry no stop order at all).
4. Missing stops: places a GTC stop on any long stock position that has no open
   sell order on it (see protect_unstopped).

Orders are only sent when execution is live and the market is open; in dry-run
it just logs what it would do.
"""
import asyncio
import logging

from app.config import settings
from app.services.risk_manager import portfolio_limits
from app.services.trading_engine import broker, executor

logger = logging.getLogger(__name__)


def _spy_change_pct() -> float | None:
    """SPY's move vs. the prior close, e.g. -0.034 for -3.4%."""
    try:
        import yfinance as yf
        info = yf.Ticker("SPY").fast_info
        last, prev = info.last_price, info.previous_close
        if last and prev:
            return (last - prev) / prev
    except Exception as e:
        logger.debug(f"Risk guard: SPY quote unavailable: {e}")
    return None


async def _close(pos: dict, why: str) -> None:
    symbol = pos.get("contract_symbol") or pos["ticker"]
    if executor.is_dry_run():
        logger.warning(f"[RISK][DRY RUN] Would close {symbol}: {why}")
        return
    try:
        await asyncio.to_thread(broker.flatten_symbol, symbol)
        logger.warning(f"[RISK] Closed {symbol} (qty {pos['qty']}): {why}")
        await executor._save_order(
            ticker=pos["ticker"], side="buy" if pos["qty"] < 0 else "sell", qty=abs(pos["qty"]),
            price=pos.get("current_price") or 0.0, stop_price=None, signal_id=None,
            source="risk_stop", quant_score=None,
            asset_class="us_option" if pos.get("contract_symbol") else "us_equity",
            contract_symbol=pos.get("contract_symbol"),
        )
    except Exception as e:
        logger.error(f"[RISK] Failed to close {symbol}: {e}")


async def run_risk_guard():
    try:
        account = await asyncio.to_thread(broker.get_account)
        positions = await asyncio.to_thread(broker.get_positions)
        market_open = await asyncio.to_thread(broker.is_market_open)
    except Exception as e:
        logger.debug(f"Risk guard skipped (broker unavailable): {e}")
        return

    equity = account["equity"]
    portfolio_limits.update_equity(equity, account.get("last_equity"))
    spy = await asyncio.to_thread(_spy_change_pct) if market_open else None
    halted = portfolio_limits.evaluate(equity, spy)

    if not market_open or not positions:
        return

    if halted and settings.flatten_on_halt:
        reason = portfolio_limits.status()["reason"]
        if executor.is_dry_run():
            logger.warning(f"[RISK][DRY RUN] Breaker tripped ({reason}) — would liquidate {len(positions)} positions")
            return
        logger.critical(f"[RISK] Breaker tripped ({reason}) — liquidating {len(positions)} positions")
        try:
            await asyncio.to_thread(broker.flatten_all)
        except Exception as e:
            logger.error(f"[RISK] flatten_all failed ({e}) — closing one by one")
            for pos in positions:
                await _close(pos, f"circuit breaker: {reason}")
        await _after_exits()
        return

    closed = []
    for pos in positions:
        limit = settings.option_max_loss_pct if pos.get("contract_symbol") else settings.position_max_loss_pct
        loss = pos.get("unrealized_pnl_pct") or 0.0
        if loss <= -limit:
            await _close(pos, f"hard stop: {loss:.1%} <= -{limit:.0%}")
            closed.append(pos["ticker"])
    if closed:
        await _after_exits()

    await protect_unstopped([p for p in positions if p["ticker"] not in closed])


_stop_failed_at: dict[str, float] = {}   # ticker -> time of last rejected protective stop
STOP_RETRY_SECONDS = 600


def protective_stop_price(pos: dict, atr: float) -> float | None:
    """Stop for a long stock position that has none: the swing ATR stop from the entry price, never
    looser than the hard per-position stop, and kept below the current price so it is a valid sell stop."""
    from app.services.adaptive.adaptive_engine import get_param
    entry, price = pos["avg_entry_price"], pos.get("current_price") or 0.0
    if price <= 0 or entry <= 0:
        return None
    floor = entry * (1 - settings.position_max_loss_pct)
    stop = entry - max(0.8, get_param("atr_stop_multiplier")) * atr if atr > 0 else floor
    stop = max(stop, floor)
    cushion = 0.5 * atr if atr > 0 else 0.02 * price
    stop = min(stop, price - cushion)   # already through its stop: exit on further weakness, not instantly
    return round(stop, 2) if stop > 0 else None


async def protect_unstopped(positions: list[dict]) -> list[dict]:
    """Backstop for positions that are open without a stop (entries from before the OTO fix, a rejected
    leg, a manual buy): place a GTC stop on every long stock position with no open sell order on it.
    Returns what it placed (or would place, in dry-run)."""
    import time
    from app.services.risk_manager import stop_loss
    longs = [p for p in positions
             if p.get("contract_symbol") is None and int(p.get("qty") or 0) > 0
             and p["ticker"] not in broker.flattening]
    if not longs:
        return []
    open_orders = await asyncio.to_thread(broker.get_open_orders)
    covered = {o["ticker"] for o in open_orders if o["side"] == "sell"}
    placed = []
    for pos in longs:
        ticker = pos["ticker"]
        if ticker in covered or time.time() - _stop_failed_at.get(ticker, 0) < STOP_RETRY_SECONDS:
            continue
        atr = await asyncio.to_thread(stop_loss.calculate_atr, ticker)
        stop = protective_stop_price(pos, atr)
        if stop is None:
            continue
        qty = int(pos["qty"])
        if executor.is_dry_run():
            logger.warning(f"[RISK][DRY RUN] {ticker} has no stop — would place sell stop {qty} @ {stop}")
        else:
            try:
                await asyncio.to_thread(broker.submit_stop_order, ticker, "sell", qty, stop)
                logger.warning(f"[RISK] {ticker} had no stop — placed GTC sell stop {qty} @ {stop}")
            except Exception as e:
                _stop_failed_at[ticker] = time.time()
                logger.error(f"[RISK] Could not place protective stop on {ticker}: {e}")
                continue
        placed.append({"ticker": ticker, "qty": qty, "stop": stop, "entry": pos["avg_entry_price"],
                       "price": pos.get("current_price"), "atr": round(atr, 2)})
    return placed


async def _after_exits():
    from app.services.trading_engine import day_journal
    try:
        await day_journal.reconcile()
    except Exception as e:
        logger.debug(f"Risk guard: journal reconcile failed: {e}")
