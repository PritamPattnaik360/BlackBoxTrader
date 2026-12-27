"""
The Alpaca account the blend trades.

By default this is a separate paper account (BLEND_ALPACA_API_KEY / BLEND_ALPACA_SECRET_KEY): the blend
holds 100+ long and short stock positions overnight, which the main bot's end-of-day flatten, hard
per-position stops and circuit breaker would otherwise act on. BLEND_USE_MAIN_ACCOUNT=true makes it use
(and take over) the main account instead.

Every order, sent or dry-run, is appended to data/blend_orders.jsonl with the price it was sized from,
so real fill costs can be checked against the backtest's assumption after three months.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[4]
JOURNAL = ROOT / "data" / "blend_orders.jsonl"
ORDER_GAP = 0.35  # seconds between orders: keeps a 200-order rebalance under Alpaca's 200 requests/minute

_client = None


def uses_main_account() -> bool:
    return not settings.blend_alpaca_api_key


def is_paper() -> bool:
    return settings.trading_mode == "paper" if uses_main_account() else settings.blend_paper


def client():
    global _client
    if _client is None:
        from alpaca.trading.client import TradingClient
        if uses_main_account():
            if not settings.alpaca_api_key:
                raise RuntimeError("No Alpaca keys configured")
            key, secret = settings.alpaca_api_key, settings.alpaca_secret_key
        else:
            key, secret = settings.blend_alpaca_api_key, settings.blend_alpaca_secret_key
        _client = TradingClient(key, secret, paper=is_paper())
    return _client


def account() -> dict:
    acct = client().get_account()
    return {
        "equity": float(acct.equity),
        "last_equity": float(acct.last_equity) if acct.last_equity else float(acct.equity),
        "cash": float(acct.cash),
        "gross": abs(float(acct.long_market_value or 0)) + abs(float(acct.short_market_value or 0)),
        "buying_power": float(acct.buying_power),
        "shorting_enabled": bool(getattr(acct, "shorting_enabled", False)),
        "trading_blocked": bool(acct.trading_blocked or acct.account_blocked),
    }


def positions() -> dict[str, float]:
    """Signed share quantity per stock symbol (options are not the blend's and are left out)."""
    held = {}
    for p in client().get_all_positions():
        if "option" in str(p.asset_class).lower():
            continue
        held[p.symbol] = float(p.qty)
    return held


def shortable() -> dict[str, bool]:
    """symbol -> shortable and easy to borrow, for every active US equity (one request)."""
    from alpaca.trading.enums import AssetClass, AssetStatus
    from alpaca.trading.requests import GetAssetsRequest
    assets = client().get_all_assets(GetAssetsRequest(status=AssetStatus.ACTIVE, asset_class=AssetClass.US_EQUITY))
    return {a.symbol: bool(a.shortable and a.easy_to_borrow) for a in assets}


def _journal(entry: dict) -> None:
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with JOURNAL.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def submit(symbol: str, qty: int, on_close: bool, sleeve: str, ref_price: float | None, note: str = "") -> str | None:
    """Market order for `qty` signed shares (positive buys); at the closing auction when `on_close`.

    Returns the Alpaca order id, or None in dry-run mode.
    """
    if qty == 0:
        return None
    entry = {"time": datetime.now(timezone.utc).isoformat(), "sleeve": sleeve, "symbol": symbol, "qty": int(qty),
             "tif": "cls" if on_close else "day", "ref_price": ref_price, "note": note,
             "dry_run": settings.blend_dry_run, "order_id": None}
    if settings.blend_dry_run:
        logger.info(f"[BLEND][DRY RUN] {sleeve}: {'buy' if qty > 0 else 'sell'} {abs(qty)} {symbol} "
                    f"{'MOC' if on_close else 'market'} {note}")
        _journal(entry)
        return None
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest
    order = client().submit_order(MarketOrderRequest(
        symbol=symbol, qty=abs(int(qty)), side=OrderSide.BUY if qty > 0 else OrderSide.SELL,
        time_in_force=TimeInForce.CLS if on_close else TimeInForce.DAY))
    entry["order_id"] = str(order.id)
    _journal(entry)
    logger.info(f"[BLEND] {sleeve}: {'buy' if qty > 0 else 'sell'} {abs(qty)} {symbol} "
                f"{'MOC' if on_close else 'market'} {note} (order {order.id})")
    time.sleep(ORDER_GAP)
    return str(order.id)


def wait_filled(order_id: str | None, timeout: float = 30.0) -> bool:
    """Poll until the order fills (True) or ends / times out (False). Dry-run orders count as filled."""
    if order_id is None:
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        order = client().get_order_by_id(order_id)
        status = str(order.status.value)
        if status == "filled":
            return True
        if status in ("canceled", "expired", "rejected", "done_for_day"):
            return False
        time.sleep(1.0)
    return False


def close_everything() -> None:
    """Cancel all open orders and close all positions on the blend account."""
    if settings.blend_dry_run:
        logger.warning("[BLEND][DRY RUN] would cancel all orders and close all positions")
        return
    client().close_all_positions(cancel_orders=True)


def journal_tail(limit: int = 100) -> list[dict]:
    if not JOURNAL.exists():
        return []
    lines = JOURNAL.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(line) for line in lines if line.strip()]
