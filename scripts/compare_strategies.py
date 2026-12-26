"""
Compare every daily backtest strategy on the same tickers, dates and fill rules.

    cd backend; python ../scripts/compare_strategies.py                       # default universe, 2018 to today
    cd backend; python ../scripts/compare_strategies.py --tickers AAPL,MSFT,NVDA --start 2020-01-01
    cd backend; python ../scripts/compare_strategies.py --synthetic 20        # offline, made-up prices

Every strategy runs through backtester.engine.run_backtest with the same rules: signals at the
close fill at the next open, 5 bp per side for commission + slippage, each strategy's own ATR
trailing stop and time stop, capital split evenly across tickers. Buy-and-hold is the bar to beat.

Prints a table (sorted by Sharpe) and saves it as JSON + markdown under data/cache/compare/.
`--synthetic N` uses N regime-switching random series (backtester/synthetic.py): good for
checking the code and how each rule behaves in trends vs chop, not evidence about real markets.
"""
import argparse
import json
import logging
import sys
import warnings
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.backtester import engine, synthetic  # noqa: E402

OUT = ROOT / "data" / "cache" / "compare"
DEFAULT_TICKERS = "AAPL,MSFT,GOOGL,AMZN,NVDA,META,JPM,XOM,JNJ,PG,HD,COST,UNH,CAT,SPY"

CURRENT = ["nlp_proxy", "sma_crossover", "regime_adaptive"]
NEW = ["trend_adx_supertrend", "donchian_breakout", "rsi2_reversion", "macd_volume", "indicator_ensemble", "regime_indicators",
       "trend_pullback", "high_52w", "squeeze_breakout", "calm_trend", "absolute_momentum", "keltner_trend",
       "obv_breakout", "strategy_vote"]


def run(tickers, start, end, strategies, loader=None, cost_bps=engine.DEFAULT_COST_BPS):
    rows = []
    for name in ["buy_and_hold", *strategies]:
        r = engine.run_backtest(tickers, start, end, 100_000.0, name, {"cost_bps": cost_bps}, loader=loader)
        if "error" in r:
            print(f"  {name}: {r['error']}")
            continue
        trades = r.get("trade_log") or []
        held = [t for t in trades if t.get("exit_ts") and t.get("entry_ts")]
        exposure = None
        if held:
            import pandas as pd
            days = sum((pd.Timestamp(t["exit_ts"]) - pd.Timestamp(t["entry_ts"])).days for t in held)
            span = (pd.Timestamp(end) - pd.Timestamp(start)).days * len(tickers)
            exposure = round(days / span, 3) if span > 0 else None
        rows.append({
            "strategy": name,
            "group": "benchmark" if name == "buy_and_hold" else ("current" if name in CURRENT else "new"),
            "total_return": r["total_return"], "cagr": r["cagr"], "sharpe": r["sharpe"],
            "sortino": r["sortino"], "max_drawdown": r["max_drawdown"], "calmar": r["calmar"],
            "win_rate": r["win_rate"], "profit_factor": r["profit_factor"], "trades": r["total_trades"],
            "time_in_market": exposure,
        })
    return sorted(rows, key=lambda x: x["sharpe"], reverse=True)


def table(rows) -> str:
    def pct(x):
        return "-" if x is None else f"{x * 100:+.1f}%"

    def num(x, nd=2):
        return "-" if x is None else ("inf" if x == float("inf") else f"{x:.{nd}f}")

    head = "| Strategy | Group | Return | CAGR | Sharpe | Max DD | Win rate | Profit factor | Trades | In market |"
    lines = [head, "|" + "---|" * 10]
    for r in rows:
        win = "-" if r["win_rate"] is None else f"{r['win_rate'] * 100:.0f}%"
        inm = "-" if r["time_in_market"] is None else f"{r['time_in_market'] * 100:.0f}%"
        lines.append(f"| {r['strategy']} | {r['group']} | {pct(r['total_return'])} | {pct(r['cagr'])} | "
                     f"{num(r['sharpe'])} | {pct(r['max_drawdown'])} | {win} | {num(r['profit_factor'])} | "
                     f"{r['trades'] or 0} | {inm} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tickers", default=DEFAULT_TICKERS)
    ap.add_argument("--start", default="2018-01-01")
    ap.add_argument("--end", default=str(date.today()))
    ap.add_argument("--cost-bps", type=float, default=engine.DEFAULT_COST_BPS)
    ap.add_argument("--synthetic", type=int, default=0, help="use N synthetic series instead of yfinance")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    warnings.filterwarnings("ignore")
    logging.basicConfig(level=logging.WARNING)

    if args.synthetic:
        universe = {f"SYN{i:02d}": synthetic.make_ohlcv(n=2520, seed=args.seed + i, start="2015-01-02")
                    for i in range(args.synthetic)}
        tickers, loader = list(universe), synthetic.loader_for(universe)
        start, end = "2016-06-01", "2024-12-31"
        strategies = [s for s in CURRENT + NEW if s not in ("regime_adaptive", "regime_indicators")]   # these need real SPY/VIX
        label = f"synthetic x{args.synthetic} (seed {args.seed})"
    else:
        tickers, loader = [t.strip().upper() for t in args.tickers.split(",") if t.strip()], None
        start, end = args.start, args.end
        strategies = CURRENT + NEW
        label = ",".join(tickers)

    print(f"Comparing {len(strategies) + 1} strategies on {label}, {start} to {end}, "
          f"next-open fills, {args.cost_bps:g} bp per side\n")
    rows = run(tickers, start, end, strategies, loader, args.cost_bps)
    md = table(rows)
    print(md)

    OUT.mkdir(parents=True, exist_ok=True)
    custom = "" if args.synthetic or args.tickers == DEFAULT_TICKERS else f"_{len(tickers)}custom-{tickers[0]}"
    stem = OUT / f"compare_{'synthetic' if args.synthetic else 'yfinance'}{custom}_{start}_{end}"
    stem.with_suffix(".json").write_text(json.dumps({"universe": label, "start": start, "end": end,
                                                     "cost_bps": args.cost_bps, "rows": rows}, indent=2))
    stem.with_suffix(".md").write_text(f"{label}, {start} to {end}\n\n{md}\n")
    print(f"\nsaved {stem}.json / .md")


if __name__ == "__main__":
    main()
