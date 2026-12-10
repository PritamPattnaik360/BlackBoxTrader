import logging
from app.config import settings

logger = logging.getLogger(__name__)
_trading_client = None


def get_trading_client():
    global _trading_client
    if _trading_client is None:
        if not settings.alpaca_api_key:
            raise RuntimeError("ALPACA_API_KEY not configured")
        from alpaca.trading.client import TradingClient
        _trading_client = TradingClient(
            settings.alpaca_api_key,
            settings.alpaca_secret_key,
            paper=(settings.trading_mode == "paper"),
        )
    return _trading_client


def reset_client():
    """Call after switching trading_mode so client re-initializes to new URL."""
    global _trading_client
    _trading_client = None


def get_account() -> dict:
    client = get_trading_client()
    acct = client.get_account()
    return {
        "equity": float(acct.equity),
        "last_equity": float(acct.last_equity) if acct.last_equity else None,   # prior close
        "cash": float(acct.cash),
        "buying_power": float(acct.buying_power),
        "portfolio_value": float(acct.portfolio_value),
        "day_trade_count": acct.daytrade_count,
        "shorting_enabled": bool(getattr(acct, "shorting_enabled", False)),
        "trading_blocked": acct.trading_blocked,
        "account_blocked": acct.account_blocked,
    }


def get_positions() -> list[dict]:
    """
    Fetch live positions from Alpaca.

    For an options contract, Alpaca's `symbol` is the full OCC contract
    (e.g. AAPL250926C00230000). Callers throughout the app (dedupe checks,
    portfolio sync, outcome/PnL tracking) key positions by *underlying*
    ticker, so this normalizes `ticker` back to the root symbol and carries
    the exact contract symbol separately for order submission on close.
    """
    from app.services.trading_engine.options_engine import parse_occ_symbol

    client = get_trading_client()
    positions = client.get_all_positions()
    result = []
    for p in positions:
        parsed = parse_occ_symbol(p.symbol)
        result.append({
            "ticker": parsed["ticker"] if parsed else p.symbol,
            "contract_symbol": p.symbol if parsed else None,
            "option_type": parsed["option_type"] if parsed else None,
            "qty": float(p.qty),
            "avg_entry_price": float(p.avg_entry_price),
            "current_price": float(p.current_price),
            "unrealized_pnl": float(p.unrealized_pl),
            "unrealized_pnl_pct": float(p.unrealized_plpc),
            "market_value": float(p.market_value),
            "asset_class": str(p.asset_class),
        })
    return result


def get_open_orders() -> list[dict]:
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    client = get_trading_client()
    orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN))
    return [_order_to_dict(o) for o in orders]


def get_all_orders(limit: int = 100) -> list[dict]:
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    client = get_trading_client()
    orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.ALL, limit=min(limit, 500)))
    return [_order_to_dict(o) for o in orders]


def submit_market_order(ticker: str, side: str, qty: float) -> dict:
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce
    client = get_trading_client()
    req = MarketOrderRequest(
        symbol=ticker,
        qty=qty,
        side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
        time_in_force=TimeInForce.DAY,
    )
    order = client.submit_order(req)
    return _order_to_dict(order)


def submit_stop_order(ticker: str, side: str, qty: float, stop_price: float) -> dict:
    from alpaca.trading.requests import StopOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce
    client = get_trading_client()
    req = StopOrderRequest(
        symbol=ticker,
        qty=qty,
        side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
        stop_price=round(stop_price, 2),
        time_in_force=TimeInForce.GTC,
    )
    order = client.submit_order(req)
    return _order_to_dict(order)


def submit_oto_order(ticker: str, side: str, qty: int, stop_price: float) -> dict:
    """
    Market entry with its protective stop attached (OTO): the stop goes live when the entry fills.
    Sending the stop as a separate order right after the market order is rejected by Alpaca
    ("potential wash trade", opposite-side order still open) and left positions with no stop.
    GTC so the stop survives overnight. Whole shares only.
    """
    from alpaca.trading.requests import MarketOrderRequest, StopLossRequest
    from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass
    client = get_trading_client()
    req = MarketOrderRequest(
        symbol=ticker,
        qty=int(qty),
        side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
        time_in_force=TimeInForce.GTC,
        order_class=OrderClass.OTO,
        stop_loss=StopLossRequest(stop_price=round(stop_price, 2)),
    )
    return _order_to_dict(client.submit_order(req))


def submit_bracket_order(ticker: str, qty: int, stop_price: float, take_profit_price: float,
                         side: str = "buy") -> dict:
    """
    Market entry with an attached stop-loss and take-profit (OCO). Day-trade entry:
    DAY time-in-force so the exit legs lapse at the close. Alpaca requires whole
    shares for bracket orders. side="buy" opens a long (stop below, target above);
    side="sell" opens a SHORT (stop above, target below).
    """
    from alpaca.trading.requests import MarketOrderRequest, StopLossRequest, TakeProfitRequest
    from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass
    client = get_trading_client()
    req = MarketOrderRequest(
        symbol=ticker,
        qty=int(qty),
        side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
        time_in_force=TimeInForce.DAY,
        order_class=OrderClass.BRACKET,
        stop_loss=StopLossRequest(stop_price=round(stop_price, 2)),
        take_profit=TakeProfitRequest(limit_price=round(take_profit_price, 2)),
    )
    return _order_to_dict(client.submit_order(req))


flattening: set[str] = set()   # symbols mid-flatten — the risk guard must not put a new stop on them


def flatten_symbol(symbol: str) -> None:
    """Cancel every open order on `symbol` (stop/bracket legs hold the shares), then liquidate."""
    flattening.add(symbol)
    try:
        _flatten_symbol(symbol)
    finally:
        flattening.discard(symbol)


def _flatten_symbol(symbol: str) -> None:
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    client = get_trading_client()
    open_orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol]))
    for o in open_orders:
        try:
            client.cancel_order_by_id(o.id)
        except Exception as e:
            logger.warning(f"Could not cancel order {o.id} on {symbol}: {e}")
    # Cancels are asynchronous: until they land the shares stay "held_for_orders" and
    # close_position is rejected with "insufficient qty available".
    if open_orders:
        import time
        for _ in range(10):
            if not client.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol])):
                break
            time.sleep(0.3)
    client.close_position(symbol)


def flatten_all() -> None:
    """Emergency liquidation: cancel every open order, then close every position."""
    client = get_trading_client()
    client.close_all_positions(cancel_orders=True)


def is_market_open() -> bool:
    return bool(get_trading_client().get_clock().is_open)


def cancel_order(order_id: str) -> None:
    client = get_trading_client()
    client.cancel_order_by_id(order_id)


def _order_to_dict(order) -> dict:
    return {
        "alpaca_order_id": str(order.id),
        "ticker": order.symbol,
        "side": str(order.side.value),
        "order_type": str(order.type.value),
        "qty": float(order.qty or 0),
        "status": str(order.status.value),
        "filled_qty": float(order.filled_qty or 0),
        "filled_avg_price": float(order.filled_avg_price) if order.filled_avg_price else None,
        "submitted_at": str(order.submitted_at) if order.submitted_at else None,
        "filled_at": str(order.filled_at) if order.filled_at else None,
    }


def get_asset_flags(symbol: str) -> dict:
    """Tradability flags needed before shorting: tradable / shortable / easy_to_borrow."""
    a = get_trading_client().get_asset(symbol)
    return {"tradable": bool(a.tradable), "shortable": bool(a.shortable),
            "easy_to_borrow": bool(a.easy_to_borrow)}


def get_last_sell_fill(symbol: str, since) -> dict | None:
    """Most recent filled SELL on `symbol` after `since` (datetime) - bracket legs included."""
    return get_last_fill(symbol, since, "sell")


def get_last_fill(symbol: str, since, side: str = "sell") -> dict | None:
    """Most recent filled order on `symbol` after `since` for the given side. A long day trade
    exits with a SELL; a short day trade exits (covers) with a BUY. Bracket legs included."""
    return _pick_fill(symbol, since, side, latest=True)


def get_first_fill(symbol: str, since, side: str = "buy") -> dict | None:
    """Earliest filled order on `symbol` after `since` for the given side: the entry fill of a day trade."""
    return _pick_fill(symbol, since, side, latest=False)


def _pick_fill(symbol: str, since, side: str, latest: bool) -> dict | None:
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus, OrderSide
    client = get_trading_client()
    orders = client.get_orders(GetOrdersRequest(
        status=QueryOrderStatus.CLOSED, symbols=[symbol],
        side=OrderSide.SELL if side == "sell" else OrderSide.BUY, after=since, limit=50,
    ))   # not nested: bracket/OTO legs are listed as their own orders, so the side filter finds them
    fills = [o for o in orders if o.filled_avg_price and o.filled_at]
    if not fills:
        return None
    o = (max if latest else min)(fills, key=lambda x: x.filled_at)
    return {"price": float(o.filled_avg_price), "type": str(o.type.value), "filled_at": o.filled_at}
