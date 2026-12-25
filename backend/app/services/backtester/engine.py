import pandas as pd
import numpy as np
import logging
from app.services.backtester.data_loader import load_ohlcv, load_intraday_ohlcv
from app.services.backtester.strategy import NLPProxyStrategy, TechnicalStrategy, IntradayORBVWAPStrategy, RegimeAdaptiveStrategy, BaseStrategy
from app.services.backtester.indicator_strategies import INDICATOR_STRATEGIES
from app.services.backtester.metrics import compute_metrics

logger = logging.getLogger(__name__)

STRATEGIES = {
    "nlp_proxy":    NLPProxyStrategy,
    "sma_crossover": TechnicalStrategy,
    "intraday_orb": IntradayORBVWAPStrategy,
    "regime_adaptive": RegimeAdaptiveStrategy,
    **INDICATOR_STRATEGIES,
}

# Commission + slippage per side, in basis points, used by the next-open simulator.
DEFAULT_COST_BPS = 5.0
# Extra calendar days loaded before `start` so 200-day indicators are warmed up on day one.
WARMUP_DAYS = 400


def _init_kwargs(cls, params: dict) -> dict:
    code = getattr(cls.__init__, "__code__", None)   # None: the class takes no arguments
    if code is None:
        return {}
    names = code.co_varnames[: code.co_argcount]
    return {k: v for k, v in params.items() if k in names}


def run_backtest(
    tickers: list[str],
    start: str,
    end: str,
    initial_capital: float = 100_000.0,
    strategy_name: str = "nlp_proxy",
    params: dict | None = None,
    loader=None,
) -> dict:
    """
    Daily backtest of one strategy over `tickers`, capital split evenly per ticker.

    params (all optional):
      fill        "next_open" (default): a signal seen at the close fills at the next open, with
                  costs, the strategy's ATR trailing stop and time stop. "close": the original
                  same-close fill with no costs or stops, kept for comparing with old results.
      cost_bps    per-side commission + slippage for "next_open" (default 5 bp)
      anything else is passed to the strategy's constructor when it takes that argument.
    loader: optional fn(ticker, start, end) -> OHLCV DataFrame, replacing the yfinance loader
            (tests and offline runs).
    """
    if strategy_name == "intraday_orb":
        return run_intraday_backtest(tickers, start, end, initial_capital, params)

    params = params or {}
    load = loader or load_ohlcv
    fill = str(params.get("fill", "next_open"))
    cost = float(params.get("cost_bps", DEFAULT_COST_BPS)) / 10_000
    StratClass = STRATEGIES.get(strategy_name, NLPProxyStrategy)
    strategy: BaseStrategy = StratClass(**_init_kwargs(StratClass, params))

    capital_per_ticker = initial_capital / len(tickers)
    all_equity: list[pd.Series] = []
    all_trades: list[pd.DataFrame] = []

    for ticker in tickers:
        try:
            # Load warm-up history so long-window indicators are ready at `start`; indicators are
            # causal, so computing them on the warm-up and trading only [start, end] leaks nothing.
            warm_start = (pd.Timestamp(start) - pd.Timedelta(days=WARMUP_DAYS)).strftime("%Y-%m-%d")
            full = load(ticker, warm_start, end)
            if full is None or full.empty or len(full.loc[start:]) < 50:
                logger.warning(f"Insufficient data for {ticker}")
                continue

            signals = strategy.generate_signals(full).loc[start:]
            df = full.loc[start:]
            if fill == "close":
                equity, trades = _simulate(df, signals, capital_per_ticker)
            else:
                equity, trades = _simulate_next_open(
                    df, signals, capital_per_ticker, cost=cost,
                    atr_mult=getattr(strategy, "atr_stop_mult", None),
                    max_hold=getattr(strategy, "max_hold", None),
                    atr_series=_atr(full).loc[start:].values,
                )
            if not trades.empty:
                trades["ticker"] = ticker
            all_equity.append(equity)
            all_trades.append(trades)
        except Exception as e:
            logger.error(f"Backtest error for {ticker}: {e}")

    if not all_equity:
        return {"error": "No data available for any ticker"}

    # Tickers can start on different dates (IPOs): align on the union of dates and hold
    # each one at its starting capital until it has data, instead of summing to NaN.
    combined_equity = (
        pd.concat(all_equity, axis=1).sort_index().ffill().bfill().sum(axis=1)
        if len(all_equity) > 1 else all_equity[0]
    )
    combined_trades = pd.concat(all_trades) if all_trades else pd.DataFrame()
    metrics = compute_metrics(combined_equity, combined_trades)
    trade_log = _trades_to_log(combined_trades)
    return {**metrics, "trade_log": trade_log}


def _simulate(df: pd.DataFrame, signals: pd.Series, capital: float) -> tuple[pd.Series, pd.DataFrame]:
    position = 0
    cash = capital
    equity = pd.Series(index=df.index, dtype=float)
    entry_price = 0.0
    entry_date = None
    trades = []

    for i, (ts, row) in enumerate(df.iterrows()):
        price = float(row["close"])
        sig = signals.iloc[i]

        if position == 0 and sig == 1:
            shares = int(cash * 0.95 / price)
            if shares > 0:
                position = shares
                entry_price = price
                entry_date = ts
                cash -= shares * price

        elif position > 0 and sig == -1:
            cash += position * price
            pnl = (price - entry_price) * position
            trades.append({"entry_ts": entry_date, "exit_ts": ts, "entry": entry_price, "exit": price, "qty": position, "pnl": pnl})
            position = 0
            entry_price = 0.0

        equity.iloc[i] = cash + position * price

    if position > 0:
        cash += position * df["close"].iloc[-1]
        equity.iloc[-1] = cash

    return equity.ffill(), pd.DataFrame(trades)


def _atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    from app.services.quant_engine.indicators import atr
    return atr(df, n)


def _simulate_next_open(
    df: pd.DataFrame,
    signals: pd.Series,
    capital: float,
    cost: float = DEFAULT_COST_BPS / 10_000,
    atr_mult: float | None = None,
    max_hold: int | None = None,
    atr_series: np.ndarray | None = None,
) -> tuple[pd.Series, pd.DataFrame]:
    """
    Long-only, no look-ahead:
      * a signal seen at the close of bar t fills at the open of t+1, paying `cost` per side
      * ATR trailing stop (if atr_mult): starts entry - atr_mult x ATR(prior bar), ratchets up with
        each close, triggers on the bar's low and fills at the stop, or the open if it gapped through
      * time stop (if max_hold): exits at the next open once the trade has been held max_hold bars
    """
    o, c, lo = df["open"].values, df["close"].values, df["low"].values
    a = atr_series if atr_series is not None else _atr(df).values
    sig = signals.reindex(df.index).fillna(0).values
    n = len(df)
    cash, pos, entry_px, stop, entry_i, pending = capital, 0, 0.0, -np.inf, -1, 0
    eq = np.full(n, capital, dtype=float)
    trades: list[dict] = []

    def close_pos(i: int, px: float, reason: str) -> None:
        nonlocal cash, pos
        fill = px * (1 - cost)
        cash += pos * fill
        trades.append({"entry_ts": df.index[entry_i], "exit_ts": df.index[i], "entry": entry_px,
                       "exit": fill, "qty": pos, "pnl": (fill - entry_px) * pos,
                       "side": "long", "exit_reason": reason, "bars_held": i - entry_i})
        pos = 0

    for i in range(n):
        # 1) orders decided at the previous close fill at this open
        if pending == 1 and pos == 0:
            px = o[i] * (1 + cost)
            shares = int(cash * 0.95 / px) if px > 0 else 0
            if shares > 0:
                pos, entry_px, entry_i = shares, px, i
                cash -= shares * px
                prev_atr = a[i - 1] if i > 0 else np.nan
                stop = px - atr_mult * prev_atr if atr_mult and np.isfinite(prev_atr) else -np.inf
        elif pending == -1 and pos > 0:
            close_pos(i, o[i], "signal")
        elif pending == -2 and pos > 0:
            close_pos(i, o[i], "time")
        pending = 0

        # 2) intrabar stop, then ratchet the trailing stop from this close
        if pos > 0:
            if lo[i] <= stop:
                close_pos(i, min(o[i], stop) if i > entry_i else stop, "stop")
            elif atr_mult and np.isfinite(a[i]):
                stop = max(stop, c[i] - atr_mult * a[i])

        # 3) read this close's signal for the next open
        if i < n - 1:
            if pos == 0 and sig[i] == 1:
                pending = 1
            elif pos > 0 and sig[i] == -1:
                pending = -1
            elif pos > 0 and max_hold and i - entry_i + 1 >= max_hold:
                pending = -2
        eq[i] = cash + pos * c[i]

    if pos > 0:
        close_pos(n - 1, c[-1], "end")
        eq[-1] = cash
    return pd.Series(eq, index=df.index), pd.DataFrame(trades)


def _trades_to_log(trades: pd.DataFrame) -> list[dict]:
    if trades.empty:
        return []
    result = []
    for _, row in trades.iterrows():
        result.append({
            "entry_ts":    str(row.get("entry_ts", "")),
            "exit_ts":     str(row.get("exit_ts", "")),
            "entry_price": round(float(row.get("entry", 0)), 2),
            "exit_price":  round(float(row.get("exit", 0)), 2),
            "qty":         int(row.get("qty", 0)),
            "pnl":         round(float(row.get("pnl", 0)), 2),
            "side":        str(row.get("side", "long")),
            "exit_reason": str(row.get("exit_reason", "")),
        })
    return result


def run_intraday_backtest(
    tickers: list[str],
    start: str,
    end: str,
    initial_capital: float = 100_000.0,
    params: dict | None = None,
) -> dict:
    """
    Replay the VWAP + Opening Range Breakout strategy on 5-minute historical bars.
    yfinance provides up to 60 days of free 5-minute data.

    Each day is simulated independently (no overnight positions).
    The equity curve is built day-by-day from daily P&L.
    """
    params   = params or {}
    strategy = IntradayORBVWAPStrategy(
        orb_minutes  = int(params.get("orb_minutes",  30)),
        stop_pct     = float(params.get("stop_pct",   0.005)),
        allow_short  = bool(params.get("allow_short", False)),
    )

    all_trades: list[dict] = []
    daily_pnl: dict[str, float] = {}  # date → net P&L across all tickers

    for ticker in tickers:
        try:
            df = load_intraday_ohlcv(ticker, start, end)
            if df.empty:
                logger.warning(f"No intraday data for {ticker}")
                continue

            # Group by trading date and simulate each day
            for day, day_df in df.groupby(df.index.date):
                day_str = str(day)
                day_trades = strategy.simulate_day(day_df)
                for t in day_trades:
                    t["ticker"] = ticker
                    all_trades.append(t)
                    daily_pnl[day_str] = daily_pnl.get(day_str, 0.0) + t["pnl"]

        except Exception as e:
            logger.error(f"Intraday backtest error for {ticker}: {e}")

    if not daily_pnl:
        return {"error": "No intraday data available. yfinance only provides 60 days of 5-minute bars."}

    # Build equity curve from daily P&L
    dates  = sorted(daily_pnl.keys())
    equity = initial_capital
    eq_points = []
    for d in dates:
        equity += daily_pnl[d]
        eq_points.append({"ts": d, "value": round(equity, 2)})

    trades_df = pd.DataFrame(all_trades) if all_trades else pd.DataFrame()
    eq_series = pd.Series(
        [p["value"] for p in eq_points],
        index=pd.to_datetime([p["ts"] for p in eq_points]),
    )
    metrics = compute_metrics(eq_series, trades_df if not trades_df.empty else None)
    metrics["equity_curve"] = eq_points

    # Enrich trade log with exit_reason
    trade_log = []
    for t in all_trades:
        trade_log.append({
            "entry_ts":    str(t.get("entry_ts", "")),
            "exit_ts":     str(t.get("exit_ts", "")),
            "ticker":      t.get("ticker", ""),
            "side":        t.get("side", "long"),
            "entry_price": round(float(t.get("entry", 0)), 2),
            "exit_price":  round(float(t.get("exit", 0)), 2),
            "qty":         int(t.get("qty", 0)),
            "pnl":         round(float(t.get("pnl", 0)), 2),
            "exit_reason": t.get("exit_reason", ""),
        })
    metrics["trade_log"] = trade_log

    # Summary breakdown
    if trade_log:
        exits = pd.DataFrame(trade_log)
        metrics["exit_reason_summary"] = exits.groupby("exit_reason")["pnl"].agg(
            count="count", total_pnl="sum", avg_pnl="mean"
        ).round(2).to_dict("index")

    return metrics
