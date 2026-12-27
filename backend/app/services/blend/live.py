"""
Live engine for the risk-managed blend (research notebook notebooks/risk_managed_blend.ipynb).

Three sleeves share one Alpaca account, each with capital = blend weight x equity:
  noise     day-trades SPY and QQQ on breaks of the noise band, flat by the close (half leverage)
  vol_spy   holds min(1.5, c / RV21) x capital in the S&P 500 (through settings.blend_spy_proxy, VOO by
            default, so it never nets against the noise sleeve's SPY trades), reset each month-end
  momentum  beta-neutral, vol-scaled 12-1 momentum: long the top decile, short the bottom decile of the
            1,000 most-traded stocks, decided at each month-end close and filled at the next close

`tick()` runs every 20 seconds. Times follow each session's own open O and close C, so half days work:
  any time   monthly preparation in a background thread when a rebalance is due (a month-end session,
             a missed one, or the first start)
  O+5m       optional (settings.blend_cash_sweep): idle cash into or out of a T-bill ETF (see sweep.py)
  O+30m ...  noise decisions every 30 minutes from the bar that just closed; market orders at once
  C-20m      monthly orders for the closing auction: SPY-proxy rebalance, then pending momentum fills
  C-15m      noise positions closed with market-on-close orders (C-10m: at market if that was missed)
  C+30m      on a month-end session, momentum targets decided from that close (filled next session)
  every tick equity high-water mark; a fall of settings.blend_stop_drawdown (5.4%) from it closes
             everything and halts until resumed (the notebook's paper-trading stop rule)

Deliberate differences from the backtest: the noise sleeve and momentum are sized from the whole
account's equity x weight rather than each sleeve's own drifted capital; momentum's capital change at a
month-end is applied with its new targets one close later; share counts are whole; stocks that cannot be
borrowed are left out of the short leg; today's minute bars come from the live feed (IEX on the free plan).
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.config import settings
from app.services.blend import account, core, data, pipeline, sweep
from app.services.blend import params as P

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[4]
STATE_PATH = ROOT / "data" / "blend_state.json"
LIVE_PANEL = "live"
STOCK_YEARS = 3
NOISE_HISTORY_SESSIONS = 170  # 126-session blend window + 15-session warm-up + margin
NOISE_WARMUP_SESSIONS = 25
RETRY_AFTER = timedelta(minutes=30)
BAR_DELAY = timedelta(seconds=15)  # let the feed publish the bar a decision reads

_lock = threading.RLock()
_worker: threading.Thread | None = None
_calendar: dict = {"day": None, "frame": None}
_noise_cache: dict = {}
_last_problem: str | None = None


def _now() -> datetime:
    return datetime.now(ET)


# --------------------------------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------------------------------


def _fresh_state() -> dict:
    return {
        "initialized": False, "started": None, "hwm": None, "drawdown": None,
        "halted": False, "halt_reason": None, "halted_at": None, "blocked": None,
        "weights": None, "vol_weight": None,   # in force
        "rebalance": None,                      # pending or last monthly rebalance
        "momentum": None,                       # pending or last momentum decision
        "momentum_decided_for": None, "momentum_held": {},
        "noise_day": None, "worker_error": None,
        "sweep": None,                          # last look at the idle cash
    }


def load_state() -> dict:
    if STATE_PATH.exists():
        return {**_fresh_state(), **json.loads(STATE_PATH.read_text(encoding="utf-8"))}
    return _fresh_state()


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, default=str), encoding="utf-8")
    tmp.replace(STATE_PATH)


# --------------------------------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------------------------------


def calendar() -> pd.DataFrame:
    today = _now().date()
    if _calendar["day"] != today:
        _calendar["frame"] = data.sessions(today - timedelta(days=400), today + timedelta(days=45))
        _calendar["day"] = today
    return _calendar["frame"]


def session_on(day: date):
    cal = calendar()
    return cal.loc[day] if day in cal.index else None


def next_session(day: date) -> date:
    later = [d for d in calendar().index if d > day]
    return later[0]


def previous_session(day: date) -> date:
    earlier = [d for d in calendar().index if d < day]
    return earlier[-1]


def is_month_end(day: date) -> bool:
    return day in calendar().index and next_session(day).month != day.month


def _latest_month_end(now: datetime, today_counts) -> date:
    """The most recent month-end session; today only if `today_counts(today's session)` is true."""
    today = now.date()
    for day in reversed([d for d in calendar().index if d <= today]):
        if is_month_end(day) and (day < today or today_counts(session_on(day))):
            return day
    raise RuntimeError("No month-end session in the calendar window")


def _trade_day(now: datetime) -> date:
    """The session whose closing auction the next monthly orders can still reach."""
    session = session_on(now.date())
    if session is not None and now < session["close"] - timedelta(minutes=25):
        return now.date()
    return next_session(now.date())


# --------------------------------------------------------------------------------------------------
# Tick
# --------------------------------------------------------------------------------------------------


def _account_or_problem() -> tuple[dict | None, str | None]:
    if account.uses_main_account():
        if not settings.blend_use_main_account:
            return None, ("no separate account: set BLEND_ALPACA_API_KEY / BLEND_ALPACA_SECRET_KEY for its own paper "
                          "account, or BLEND_USE_MAIN_ACCOUNT=true to let it take over the main account")
        from app.services.trading_engine import executor
        if executor.is_autonomous():
            return None, "the autopilot is trading the same account; turn it off (or give the blend its own account)"
    acct = account.account()
    if acct["trading_blocked"]:
        return acct, "the Alpaca account is blocked from trading"
    if not acct["shorting_enabled"]:
        return acct, "shorting is disabled on the account (the noise and momentum sleeves short)"
    return acct, None


def tick(now: datetime | None = None) -> None:
    global _last_problem
    now = now or _now()
    with _lock:
        state = load_state()
        try:
            acct, problem = _account_or_problem()
        except Exception as e:
            logger.debug(f"[BLEND] tick skipped, broker unavailable: {e}")
            return
        if problem:
            if problem != _last_problem:
                logger.warning(f"[BLEND] not trading: {problem}")
                _last_problem = problem
            state["blocked"] = problem
            save_state(state)
            return
        _last_problem, state["blocked"] = None, None

        _track_equity(state, acct)
        if not state["halted"]:
            today = now.date()
            session = session_on(today)
            actions = [("workers", lambda: _maybe_start_workers(state, now))]
            if session is not None:
                open_, close_ = session["open"], session["close"]
                minutes = lambda k: timedelta(minutes=k)  # noqa: E731
                if settings.blend_cash_sweep and open_ + minutes(5) <= now < open_ + minutes(25):
                    actions.append(("cash sweep", lambda: _sweep_cash(state, today, acct)))
                if open_ + minutes(30) <= now < close_ - minutes(15):
                    actions.append(("noise", lambda: _noise_step(state, now, session)))
                if close_ - minutes(20) <= now < close_ - minutes(11):
                    actions.append(("monthly orders", lambda: _send_monthly(state, today, acct)))
                if close_ - minutes(15) <= now < close_ - minutes(10):
                    actions.append(("noise close", lambda: _noise_exit(state, today, on_close=True)))
                if close_ - minutes(10) <= now < close_:
                    actions.append(("noise close fallback", lambda: _noise_exit(state, today, on_close=False)))
            for name, action in actions:
                try:
                    action()
                except Exception as e:  # one failing step must not block the others; it retries next tick
                    logger.exception(f"[BLEND] {name} failed: {e}")
        save_state(state)


def _track_equity(state: dict, acct: dict) -> None:
    if not state["initialized"] or state["halted"]:
        return
    equity = acct["equity"]
    state["hwm"] = max(state["hwm"] or equity, equity)
    state["drawdown"] = equity / state["hwm"] - 1
    if state["drawdown"] <= -settings.blend_stop_drawdown:
        _halt(state, f"stop rule: equity ${equity:,.0f} is {state['drawdown']:.1%} below its high of "
                     f"${state['hwm']:,.0f} (limit -{settings.blend_stop_drawdown:.1%})")


def _halt(state: dict, reason: str) -> None:
    logger.critical(f"[BLEND] HALT: {reason}; closing every position")
    try:
        account.close_everything()
    except Exception as e:
        logger.error(f"[BLEND] close_everything failed: {e}")
    state.update(halted=True, halt_reason=reason, halted_at=_now().isoformat())


# --------------------------------------------------------------------------------------------------
# Background work: monthly preparation and momentum decisions
# --------------------------------------------------------------------------------------------------


def _recent_error(state: dict, job: str) -> bool:
    error = state.get("worker_error")
    return bool(error and error["job"] == job and _now() - datetime.fromisoformat(error["at"]) < RETRY_AFTER)


def _start_worker(state: dict, job: str, fn, *args) -> None:
    global _worker
    if (_worker and _worker.is_alive()) or _recent_error(state, job):
        return

    def run():
        try:
            fn(*args)
        except Exception as e:
            logger.exception(f"[BLEND] {job} failed; retrying in {RETRY_AFTER}")
            with _lock:
                st = load_state()
                st["worker_error"] = {"job": job, "at": _now().isoformat(), "error": str(e)[:500]}
                save_state(st)

    _worker = threading.Thread(target=run, name=f"blend-{job}", daemon=True)
    _worker.start()


def worker_running() -> str | None:
    return _worker.name if _worker and _worker.is_alive() else None


def _maybe_start_workers(state: dict, now: datetime) -> None:
    if not state["initialized"]:
        if state["rebalance"] is None:
            _start_worker(state, "bootstrap", _prepare, now, True)
        return
    # A month-end's weights are prepared from 07:00 that morning (data through the day before).
    due = _latest_month_end(now, lambda session: now.hour >= 7).isoformat()
    if state["rebalance"] is None or state["rebalance"]["decided"] < due:
        _start_worker(state, "rebalance", _prepare, now, False)
        return
    # Its momentum targets need its own close.
    due = _latest_month_end(now, lambda session: now >= session["close"] + timedelta(minutes=30)).isoformat()
    if (state["momentum_decided_for"] or "") < due:
        _start_worker(state, "momentum", _decide_momentum, date.fromisoformat(due), now)


def _ensure_stocks(end: date) -> core.StockData:
    """The live stock panel through `end`: one day appended when possible, else a full refetch."""
    meta = data.stock_meta(LIVE_PANEL)
    start = end - timedelta(days=365 * STOCK_YEARS)
    if (meta and meta.get("complete") and meta["end"] <= end.isoformat()
            and (end - date.fromisoformat(meta["end"])).days <= 7
            and date.fromisoformat(meta["start"]) >= start - timedelta(days=45)):
        data.refresh_stocks(LIVE_PANEL, start, end, mode="append")
    else:
        data.refresh_stocks(LIVE_PANEL, start, end, mode="full")
    stocks = data.load_stocks(LIVE_PANEL)
    if stocks.days[-1] != end:
        raise RuntimeError(f"Stock bars end {stocks.days[-1]}, expected {end}")
    return stocks


def _spy_series(end: date) -> pd.Series:
    return data.daily_closes("SPY", date.fromisoformat(P.DAILY_START), end, "all")


def _noise_grids(end: date, sessions_back: int, today: tuple | None = None) -> dict[str, core.MinuteGrid]:
    """Minute grids for the noise symbols over the `sessions_back` sessions through `end`.

    `today` = (session row, now) appends today's bars so far from the live feed as an unfinished last day.
    """
    cal = calendar()
    prior = [d for d in cal.index if d <= end]
    start = prior[-sessions_back]
    grids = {}
    for symbol in P.NOISE_SYMBOLS:
        key = (symbol, start, end)
        if key not in _noise_cache:
            minutes = data.minute_history(symbol, start, end)
            adjusted = data.daily_closes(symbol, start - timedelta(days=40), end, "all")
            official = data.daily_closes(symbol, start - timedelta(days=40), end, "raw")
            if len(_noise_cache) > 8:
                _noise_cache.clear()
            _noise_cache[key] = (minutes, adjusted, official)
        minutes, adjusted, official = _noise_cache[key]
        last_day = end
        if today is not None:
            session, now = today
            live = data.today_minutes(symbol, session["open"], now, settings.blend_live_feed)
            minutes = pd.concat([minutes, live]).sort_index()
            last_day = now.date()
        window = cal.loc[(cal.index >= start) & (cal.index <= last_day)]
        grids[symbol] = data.build_grid(symbol, minutes, window, adjusted, official, open_last_day=today is not None)
    return grids


def _prepare(now: datetime, bootstrap: bool) -> None:
    """Monthly weights (blend split and SPY weight) from data through the close before the trade day.

    On the first start it also takes the latest momentum decision, so all three sleeves open together.
    """
    trade_day = _trade_day(now)
    data_end = previous_session(trade_day)
    logger.info(f"[BLEND] preparing the {'first' if bootstrap else 'monthly'} rebalance for the {trade_day} close "
                f"(data through {data_end})")
    spy = _spy_series(data_end)
    spy = spy[spy.index <= data_end]
    dates = list(spy.index) + [trade_day]
    md = pipeline.MarketData(
        spy_dates=dates, spy_close=np.append(spy.to_numpy(), np.nan),
        grids=_noise_grids(data_end, NOISE_HISTORY_SESSIONS), stocks=_ensure_stocks(data_end),
        next_session=next_session(trade_day))
    sleeves = pipeline.build_sleeves(md)
    i = pipeline.latest_month_end(sleeves)
    weights = pipeline.weights_at(sleeves, i)
    if weights is None:
        raise RuntimeError(f"Not enough sleeve history for blend weights at {dates[i]}")
    rebalance = {"trade_date": trade_day.isoformat(), "decided": dates[i].isoformat(), "weights": weights,
                 "vol_weight": float(sleeves.vol_weights[i]), "sent": False, "first": bootstrap}
    momentum = None
    if bootstrap:
        t = max(sleeves.momentum_targets)
        momentum = _momentum_record(md.stocks, t, sleeves.momentum_targets[t], sleeves.momentum_scales[t], trade_day)
    with _lock:
        state = load_state()
        state["rebalance"] = rebalance
        if momentum:
            state["momentum"] = momentum
            state["momentum_decided_for"] = momentum["decided"]
        state["worker_error"] = None
        save_state(state)
    logger.info(f"[BLEND] rebalance for {trade_day}: weights "
                + ", ".join(f"{k} {v:.0%}" for k, v in weights.items())
                + f"; SPY weight {rebalance['vol_weight']:.2f}"
                + (f"; momentum from {momentum['decided']}: {len(momentum['targets'])} names" if momentum else ""))


def _momentum_record(stocks: core.StockData, t: int, weights: np.ndarray, scale: float, fill: date) -> dict:
    nonzero = np.flatnonzero(weights)
    return {"decided": stocks.days[t].isoformat(), "fill_date": fill.isoformat(), "scale": float(scale),
            "targets": {stocks.symbols[k]: float(weights[k]) for k in nonzero},
            "long": int((weights > 0).sum()), "short": int((weights < 0).sum()),
            "gross": float(np.abs(weights).sum()), "sent": False}


def _decide_momentum(month_end: date, now: datetime) -> None:
    """Momentum targets from the month-end close (notebook 6a); they fill at the next session's close."""
    stocks = _ensure_stocks(month_end)
    spy = _spy_series(month_end)
    spy = spy[spy.index <= month_end]
    stock_spy = pipeline.stock_spy_returns(stocks, list(spy.index), pipeline.spy_returns(spy.to_numpy()))
    ends = pipeline.momentum_month_ends(stocks, next_session(month_end))
    t = len(stocks.days) - 1
    if not ends or ends[-1] != t:
        raise RuntimeError(f"{month_end} is not a momentum decision day in the stock data")
    recent = [m for m in ends if m >= t - 260]  # enough unscaled history for the 126-day scale
    base = {m: core.beta_neutral_targets(stocks, stock_spy, m) for m in recent}
    scaled, scales = core.vol_scaled(base, stocks)
    if t not in scaled:
        raise RuntimeError("Momentum scale needs more history")
    record = _momentum_record(stocks, t, scaled[t], scales[t], _trade_day(now))
    with _lock:
        state = load_state()
        state["momentum"] = record
        state["momentum_decided_for"] = month_end.isoformat()
        state["worker_error"] = None
        save_state(state)
    logger.info(f"[BLEND] momentum decided at {month_end}: {record['long']} long / {record['short']} short, "
                f"scale {record['scale']:.2f}, gross {record['gross']:.2f}x; fills at the {record['fill_date']} close")


# --------------------------------------------------------------------------------------------------
# Monthly orders
# --------------------------------------------------------------------------------------------------


def _send_monthly(state: dict, today: date, acct: dict) -> None:
    rebalance = state.get("rebalance")
    if rebalance and not rebalance["sent"] and rebalance["trade_date"] <= today.isoformat():
        _rebalance_spy(rebalance, acct["equity"])
        rebalance["sent"], rebalance["sent_at"] = True, _now().isoformat()
        state["weights"], state["vol_weight"] = rebalance["weights"], rebalance["vol_weight"]
        if not state["initialized"]:
            state.update(initialized=True, started=today.isoformat(), hwm=acct["equity"], drawdown=0.0)
    momentum = state.get("momentum")
    if momentum and not momentum["sent"] and momentum["fill_date"] <= today.isoformat() and state.get("weights"):
        _fill_momentum(momentum, state["weights"]["momentum"] * acct["equity"])
        momentum["sent"], momentum["sent_at"] = True, _now().isoformat()
        state["momentum_held"] = momentum["targets"]


def _rebalance_spy(rebalance: dict, equity: float) -> None:
    proxy = settings.blend_spy_proxy
    price = data.latest_prices([proxy], settings.blend_live_feed)[proxy]
    target = int(rebalance["weights"]["vol_spy"] * equity * rebalance["vol_weight"] / price)
    held = 0 if settings.blend_dry_run else int(account.positions().get(proxy, 0))
    account.submit(proxy, target - held, on_close=True, sleeve="vol_spy", ref_price=price,
                   note=f"to {target} shares (SPY weight {rebalance['vol_weight']:.2f})")


def momentum_orders(targets: dict[str, float], capital: float, held: dict[str, float], prices: dict[str, float],
                    borrowable: dict[str, bool]) -> list[tuple[str, int, int]]:
    """(symbol, current shares, target shares) for every name that must change.

    Whole shares, rounded toward zero. A short is only opened or enlarged in stocks Alpaca can lend.
    """
    changes = []
    for symbol in sorted(set(targets) | set(held)):
        current = int(held.get(symbol, 0))
        weight = targets.get(symbol, 0.0)
        price = prices.get(symbol)
        if weight == 0:
            target = 0
        elif not price:
            logger.warning(f"[BLEND] momentum: no price for {symbol}; left unchanged")
            continue
        else:
            target = int(weight * capital / price)
        if target < min(current, 0) and not borrowable.get(symbol, False):
            target = min(current, 0)  # cannot borrow more
        if target != current:
            changes.append((symbol, current, target))
    return changes


def _fill_momentum(momentum: dict, capital: float) -> None:
    exclude = {*P.NOISE_SYMBOLS, settings.blend_spy_proxy, settings.blend_cash_etf}
    held = {} if settings.blend_dry_run else {s: q for s, q in account.positions().items() if s not in exclude}
    symbols = sorted(set(momentum["targets"]) | set(held))
    prices = data.latest_prices(symbols, settings.blend_live_feed)
    borrowable = account.shortable()
    changes = momentum_orders(momentum["targets"], capital, held, prices, borrowable)
    skipped = [s for s, w in momentum["targets"].items() if w < 0 and not borrowable.get(s, False)]
    if skipped:
        logger.warning(f"[BLEND] momentum: {len(skipped)} shorts not borrowable, left out: {', '.join(skipped[:20])}")
    logger.info(f"[BLEND] momentum fill: {len(changes)} orders on ${capital:,.0f} of sleeve capital")
    for symbol, current, target in changes:
        try:
            if current != 0 and target != 0 and (current > 0) != (target > 0):
                # One order cannot cross zero: close the old side now, open the new one at the close.
                order = account.submit(symbol, -current, on_close=False, sleeve="momentum",
                                       ref_price=prices.get(symbol), note="close before switching side")
                if not account.wait_filled(order):
                    logger.warning(f"[BLEND] momentum: {symbol} did not close; new side skipped")
                    continue
                account.submit(symbol, target, on_close=True, sleeve="momentum", ref_price=prices.get(symbol))
            else:
                account.submit(symbol, target - current, on_close=True, sleeve="momentum",
                               ref_price=prices.get(symbol), note=f"to {target}")
        except Exception as e:
            logger.error(f"[BLEND] momentum order for {symbol} failed: {e}")


# --------------------------------------------------------------------------------------------------
# Idle cash
# --------------------------------------------------------------------------------------------------


def _sweep_cash(state: dict, today: date, acct: dict) -> None:
    """Once a day: move the T-bill holding to its target (rules in sweep.py)."""
    previous = state.get("sweep") or {}
    if not state["initialized"] or previous.get("date") == today.isoformat():
        return
    etf = settings.blend_cash_etf
    price = data.latest_prices([etf], settings.blend_live_feed)[etf]
    shares = int(previous.get("shares", 0) if settings.blend_dry_run else account.positions().get(etf, 0))
    equity, held = acct["equity"], shares * price
    # A dry-run holding was never paid for, so the account's cash and gross don't include it.
    booked = 0.0 if settings.blend_dry_run else held
    target = sweep.target_value(equity, acct["cash"] + booked, acct["gross"] - booked)

    rebalance, momentum = state.get("rebalance"), state.get("momentum")
    day = today.isoformat()
    due = bool((rebalance and not rebalance["sent"] and rebalance["trade_date"] <= day)
               or (momentum and not momentum["sent"] and momentum["fill_date"] <= day))
    if due:  # leave room for this afternoon's closing-auction orders
        source = rebalance if rebalance and not rebalance["sent"] and rebalance["trade_date"] <= day else state
        targets = (momentum["targets"] if momentum and not momentum["sent"] and momentum["fill_date"] <= day
                   else state["momentum_held"])
        target = min(target, sweep.target_value(
            equity, *sweep.after_monthly_orders(equity, source["weights"], source["vol_weight"], targets)))

    want = int(target / price)
    top_up = bool(previous.get("monthly_orders", True))  # first run, or monthly orders filled last session
    trade = want != shares and sweep.should_trade(held, want * price, equity, top_up)
    # Recorded before the order goes out: a rejected order must not be re-sent every 20 seconds.
    state["sweep"] = {"date": day, "etf": etf, "shares": want if trade else shares, "target": target,
                      "monthly_orders": due}
    if trade:
        account.submit(etf, want - shares, on_close=False, sleeve="cash_sweep", ref_price=price,
                       note=f"to {want} shares")


# --------------------------------------------------------------------------------------------------
# Noise sleeve (intraday)
# --------------------------------------------------------------------------------------------------


def _noise_qty(day: dict, symbol: str) -> int:
    if settings.blend_dry_run:
        return int(day["dry_positions"].get(symbol, 0))
    return int(account.positions().get(symbol, 0))


def _noise_order(day: dict, symbol: str, qty: int, on_close: bool, price: float | None, note: str) -> bool:
    order = account.submit(symbol, qty, on_close=on_close, sleeve="noise", ref_price=price, note=note)
    if settings.blend_dry_run:
        day["dry_positions"][symbol] = day["dry_positions"].get(symbol, 0) + qty
        return True
    return on_close or account.wait_filled(order)


def _noise_day(state: dict, today: date) -> dict:
    day = state.get("noise_day")
    if day and day["date"] == today.isoformat():
        return day
    previous = day or {"dry_positions": {}}
    day = {"date": today.isoformat(), "equity": account.account()["last_equity"], "shares": {}, "leverage": {},
           "done": [], "moc_sent": False, "fallback_sent": False, "dry_positions": previous["dry_positions"],
           "last": {}}
    for symbol in P.NOISE_SYMBOLS:  # a position here now means a missed close: never hold it overnight
        qty = _noise_qty(day, symbol)
        if qty:
            logger.warning(f"[BLEND] noise: {qty} {symbol} left from a missed close; closing it")
            _noise_order(day, symbol, -qty, False, None, "left over from a missed close")
    state["noise_day"] = day
    return day


def _noise_step(state: dict, now: datetime, session) -> None:
    if not state.get("weights"):
        return  # not allocated yet: the first rebalance sets the noise sleeve's capital
    today = now.date()
    day = _noise_day(state, today)
    if day["moc_sent"]:
        return
    elapsed = now - session["open"] - BAR_DELAY
    minute_now = int(elapsed.total_seconds() // 60)
    due = [m for m in core.decision_minutes(int(session["minutes"]) - 1) if m + 1 <= minute_now and m not in day["done"]]
    if not due:
        return
    m = due[-1]
    day["done"].extend(due[:-1])  # superseded decisions are not replayed
    if minute_now - (m + 1) > 10:
        logger.warning(f"[BLEND] noise: decision at minute {m} is stale; skipped")
        day["done"].append(m)
        return
    grids = _noise_grids(previous_session(today), NOISE_WARMUP_SESSIONS, today=(session, now))
    waiting = False
    for symbol, grid in grids.items():
        try:
            waiting |= _noise_decide(state, day, grid, m, minute_now)
        except Exception as e:
            logger.error(f"[BLEND] noise decision for {symbol} failed: {e}")
    if not waiting:
        day["done"].append(m)


def _noise_decide(state: dict, day: dict, grid: core.MinuteGrid, m: int, minute_now: int) -> bool:
    """One symbol's decision at minute m. Returns True if its bar is not published yet (retry next tick)."""
    symbol, today = grid.symbol, date.fromisoformat(day["date"])
    if grid.days[-1] != today:
        logger.warning(f"[BLEND] noise: no {symbol} bars today yet")
        return minute_now - (m + 1) < 3
    d = len(grid.days) - 1
    inputs = core.day_inputs(grid, d, P.NOISE)
    if inputs is None:
        logger.warning(f"[BLEND] noise: {symbol} has no opening bar or too little history today; not trading it")
        return False
    if symbol not in day["shares"]:
        capital = state["weights"]["noise"] * day["equity"] / len(P.NOISE_SYMBOLS)
        day["shares"][symbol] = int(capital * inputs["leverage"] / inputs["open"])
        day["leverage"][symbol] = inputs["leverage"]
    shares = day["shares"][symbol]
    price = grid.close[d, m]
    if not np.isfinite(price):
        return minute_now - (m + 1) < 3
    current = _noise_qty(day, symbol)
    position = int(np.sign(current))
    upper, lower, vwap = (float(inputs[k][m]) for k in ("upper", "lower", "vwap"))
    target = core.decide(position, float(price), upper, lower, vwap)
    day["last"][symbol] = {"minute": m, "price": float(price), "upper": upper, "lower": lower, "vwap": vwap,
                           "position": position, "target": target}
    if target == position or shares == 0:
        return False
    if current != 0:
        note = "reverse" if target != 0 else f"exit (price {price:.2f} back inside {lower:.2f}-{upper:.2f} / VWAP)"
        if not _noise_order(day, symbol, -current, False, float(price), note):
            logger.warning(f"[BLEND] noise: {symbol} exit did not fill; no new entry")
            return False
    if target != 0:
        side = "long above" if target > 0 else "short below"
        _noise_order(day, symbol, target * shares, False, float(price),
                     f"{side} band {upper if target > 0 else lower:.2f} (leverage {day['leverage'][symbol]:.2f})")
    return False


def _noise_exit(state: dict, today: date, on_close: bool) -> None:
    day = state.get("noise_day")
    if not day or day["date"] != today.isoformat() or day["moc_sent"] or (not on_close and day["fallback_sent"]):
        return
    for symbol in P.NOISE_SYMBOLS:
        qty = _noise_qty(day, symbol)
        if qty:
            try:
                _noise_order(day, symbol, -qty, on_close, None, "end of day" if on_close else "end of day (missed MOC)")
            except Exception as e:
                logger.error(f"[BLEND] noise exit for {symbol} failed: {e}")
    day["moc_sent" if on_close else "fallback_sent"] = True


# --------------------------------------------------------------------------------------------------
# Controls and status (API)
# --------------------------------------------------------------------------------------------------


def halt(reason: str = "halted by hand") -> dict:
    with _lock:
        state = load_state()
        _halt(state, reason)
        save_state(state)
        return state


def resume() -> dict:
    """Clear a halt. Positions were closed, so the blend starts over with a fresh first rebalance."""
    with _lock:
        state = _fresh_state()
        save_state(state)
        logger.warning("[BLEND] resumed: the next session's close re-opens all three sleeves")
        return state


def status() -> dict:
    state = load_state()
    result = {"enabled": settings.blend_enabled, "dry_run": settings.blend_dry_run,
              "account": "main" if account.uses_main_account() else "separate", "paper": account.is_paper(),
              "spy_proxy": settings.blend_spy_proxy, "stop_drawdown": settings.blend_stop_drawdown,
              "worker": worker_running(), "state": state}
    try:
        acct = account.account()
        held = account.positions()
        exclude = {*P.NOISE_SYMBOLS, settings.blend_spy_proxy, settings.blend_cash_etf}
        momentum = {s: q for s, q in held.items() if s not in exclude}
        result["equity"] = acct["equity"]
        result["positions"] = {
            "noise": {s: held[s] for s in P.NOISE_SYMBOLS if s in held},
            "vol_spy": {settings.blend_spy_proxy: held.get(settings.blend_spy_proxy, 0)},
            "cash_sweep": {settings.blend_cash_etf: held.get(settings.blend_cash_etf, 0)},
            "momentum": {"long": sum(q > 0 for q in momentum.values()), "short": sum(q < 0 for q in momentum.values())},
        }
    except Exception as e:
        result["account_error"] = str(e)
    return result
