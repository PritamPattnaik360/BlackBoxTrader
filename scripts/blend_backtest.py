"""
Backtest the risk-managed blend on Alpaca data and compare it with the research notebook (notebooks/risk_managed_blend.ipynb).

    cd backend; python ../scripts/blend_backtest.py            # through the last full session
    cd backend; python ../scripts/blend_backtest.py --end 2026-12-04   # the notebook's end date

It runs the live engine's own pipeline (app/services/blend) with the adopted R1 rules. The first run
downloads ~10 years of minute bars for SPY/QQQ and daily bars for every listed US common stock
(~3,500 requests, about 25 minutes at the default 150 requests a minute); everything is cached under
data/cache/blend/ and an interrupted download resumes where it stopped.

Data differs from the notebook's (Alpaca instead of its private database, and an approximate
common-stock filter), so expect numbers close to, not identical with, the notebook's.
"""
import argparse
import logging
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.blend import core, data, pipeline  # noqa: E402
from app.services.blend import params as P  # noqa: E402

OUT = data.CACHE / "backtest"
NOTEBOOK = {  # April 2018 - 4 December 2026, net of costs (notebook summary and conclusions)
    "blend (R1)": {"net_cagr": 0.085, "vol": 0.061, "net_sharpe": 1.37, "max_dd": -0.052, "worst_month": -0.031},
    "momentum 6a": {"net_cagr": 0.082, "vol": 0.134, "net_sharpe": 0.66, "max_dd": -0.147, "worst_month": -0.093},
    "SPY": {"net_cagr": 0.141, "vol": 0.188, "net_sharpe": 0.80, "max_dd": -0.338, "worst_month": -0.126},
}


def load(end: date) -> pipeline.MarketData:
    start = date.fromisoformat(P.DAILY_START)
    t0 = time.time()
    calendar = data.sessions(start, end)
    spy = data.daily_closes("SPY", start, end, "all")
    print(f"SPY daily: {len(spy)} sessions {spy.index[0]} to {spy.index[-1]}")
    grids = {}
    for symbol in P.NOISE_SYMBOLS:
        minutes = data.minute_history(symbol, date(2016, 1, 1), end)
        adjusted = data.daily_closes(symbol, start, end, "all")
        official = data.daily_closes(symbol, start, end, "raw")
        grids[symbol] = data.build_grid(symbol, minutes, calendar, adjusted, official)
        print(f"{symbol} minute grid: {len(grids[symbol].days)} sessions ({time.time() - t0:.0f}s)")
    if grids["SPY"].days != grids["QQQ"].days:
        raise ValueError("SPY and QQQ sessions differ")
    data.refresh_stocks("backtest", start, end, mode="full")
    stocks = data.load_stocks("backtest")
    print(f"stocks: {len(stocks.symbols):,} symbols, {len(stocks.days)} sessions {stocks.days[0]} to {stocks.days[-1]} "
          f"({time.time() - t0:.0f}s)")
    return pipeline.MarketData(list(spy.index), spy.to_numpy(), grids, stocks)


def stop_level(returns: np.ndarray, seed: int = 7) -> tuple[float, tuple[float, float]]:
    """Notebook cell 50: 5th percentile of six-month max drawdowns, and the 90% Sharpe interval (21-day blocks)."""
    rng = np.random.default_rng(seed)

    def paths(length: int, count: int) -> np.ndarray:
        blocks = -(-length // 21)
        starts = rng.integers(0, len(returns) - 21 + 1, size=(count, blocks))
        return returns[(starts[:, :, None] + np.arange(21)).reshape(count, -1)[:, :length]]

    sharpes = []
    for _ in range(10):
        full = paths(len(returns), 1000)
        sharpes.append(full.mean(axis=1) / full.std(axis=1, ddof=1) * np.sqrt(P.TRADING_DAYS))
    sharpes = np.concatenate(sharpes)
    six = paths(126, 10_000)
    equity = np.concatenate([np.ones((10_000, 1)), np.cumprod(1 + six, axis=1)], axis=1)
    drawdowns = (equity / np.maximum.accumulate(equity, axis=1) - 1).min(axis=1)
    return float(np.quantile(drawdowns, 0.05)), (float(np.quantile(sharpes, 0.05)), float(np.quantile(sharpes, 0.95)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--end", type=date.fromisoformat, default=None, help="last session (default: yesterday)")
    parser.add_argument("--rate", type=int, default=150, help="Alpaca requests per minute")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    data.set_rate(args.rate)
    end = args.end or (datetime.now(data.ET).date() - timedelta(days=1))

    md = load(end)
    t0 = time.time()
    sleeves = pipeline.build_sleeves(md)
    blend, rebalances = pipeline.run_blend(sleeves)
    print(f"sleeves and blend built in {time.time() - t0:.0f}s; blend opens at the {rebalances[0]['date']} close")
    first = min(sleeves.vol_weights)
    print(f"first SPY weight set at the {md.spy_dates[first]} close (notebook: 2017-01-31)")

    window_start, window_end = blend.index[0], blend.index[-1]
    spy_on = dict(zip(md.spy_dates, sleeves.spy_return))
    spy_frame = pd.DataFrame({"net": sleeves.spy_return, "gross": sleeves.spy_return,
                              "turnover": 0.0, "orders": 0}, index=pd.Index(md.spy_dates, name="date"))
    versions = {"blend (R1)": blend, "noise (half)": sleeves.noise, "vol-managed SPY": sleeves.vol_spy,
                "momentum 6a": sleeves.momentum, "SPY": spy_frame}
    in_window = {name: f[(f.index >= window_start) & (f.index <= window_end)].sort_index() for name, f in versions.items()}
    for name, frame in in_window.items():
        if list(frame.index) != list(in_window["SPY"].index):
            raise ValueError(f"{name} does not cover every session of the window")

    periods = {"full": lambda f: f, "before 2024": lambda f: f[f.index < date(2024, 1, 1)],
               "2024 on": lambda f: f[f.index >= date(2024, 1, 1)]}
    rows = [{"version": name, "period": period, **core.risk_summary(cut(frame), spy_on)}
            for name, frame in in_window.items() for period, cut in periods.items()]
    table = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    table.to_csv(OUT / "periods.csv", index=False)
    blend.to_csv(OUT / "blend_daily.csv")
    pd.DataFrame([{"date": r["date"], **dict(zip(sleeves.blend, r["weights"])), "cost_bps": r["cost"] * 1e4}
                  for r in rebalances]).to_csv(OUT / "blend_weights.csv", index=False)

    pd.set_option("display.width", 200)
    full = table[table["period"] == "full"].set_index("version")
    shown = full[["net_cagr", "vol", "net_sharpe", "max_dd", "worst_month", "beta_spy", "turnover_annual"]]
    print(f"\n{window_start} to {window_end}, net of costs")
    print(shown.to_string(formatters={
        "net_cagr": "{:.1%}".format, "vol": "{:.1%}".format, "net_sharpe": "{:.2f}".format, "max_dd": "{:.1%}".format,
        "worst_month": "{:.1%}".format, "beta_spy": "{:.2f}".format, "turnover_annual": "{:.0f}x".format}))
    print("\nnotebook (April 2018 - 4 December 2026):")
    for name, ref in NOTEBOOK.items():
        print(f"  {name:<16} return {ref['net_cagr']:.1%}  vol {ref['vol']:.1%}  Sharpe {ref['net_sharpe']:.2f}  "
              f"max drawdown {ref['max_dd']:.1%}  worst month {ref['worst_month']:.1%}")

    halves = table[table["period"] != "full"].pivot(index="version", columns="period", values="net_sharpe")
    print("\nSharpe before / from 2024:\n" + halves.round(2).to_string())
    names = ["noise (half)", "vol-managed SPY", "momentum 6a", "SPY"]
    corr = np.corrcoef(np.array([in_window[n]["net"].to_numpy() for n in names]))
    print("\ncorrelations of daily returns:\n" + pd.DataFrame(corr, index=names, columns=names).round(2).to_string())
    weights = pd.DataFrame([r["weights"] for r in rebalances], columns=list(sleeves.blend))
    print("\naverage blend weights: " + ", ".join(f"{k} {v:.0%}" for k, v in weights.mean().items()))
    stop, interval = stop_level(blend["net"].to_numpy())
    print(f"stop rule: 5th percentile six-month drawdown {stop:.1%} (notebook -5.4%); "
          f"Sharpe 90% interval {interval[0]:.2f} to {interval[1]:.2f} (notebook 0.92 to 1.83)")
    print(f"\nsaved to {OUT}")


if __name__ == "__main__":
    main()
