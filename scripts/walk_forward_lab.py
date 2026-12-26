"""
Walk-forward test of the portfolio strategies in backtester/portfolio_strategies.py.

    cd backend; python ../scripts/walk_forward_lab.py                 # real prices from Yahoo (yfinance)
    cd backend; python ../scripts/walk_forward_lab.py --synthetic     # offline, made-up prices (code check only)

How a strategy is judged (fixed before any real-price run, see docs/walk_forward_lab.md):
  * each year from FIRST_OOS_YEAR on is traded with the grid setting that had the best Sharpe on
    the years before it; those years stitched together are the out-of-sample (OOS) record
  * fills at the next open, 5 bp per side; also rerun at 15 bp per side
  * PASS needs all of: OOS Sharpe >= 0.4; OOS CAGR > 0 at 15 bp; OOS CAGR > 0 in both halves of the
    OOS span; and the median grid setting also positive over the OOS span (no knife-edge settings)
The "hindsight" columns show the best single setting picked with the whole history, which is what
a plain backtest reports; the gap to OOS is how much the plain backtest flatters a strategy.

Writes markdown + JSON under data/cache/walk_forward/.
"""
import argparse
import json
import sys
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.backtester import portfolio_strategies as ps  # noqa: E402
from app.services.backtester.walk_forward import metrics, portfolio_returns, walk_forward  # noqa: E402

OUT = ROOT / "data" / "cache" / "walk_forward"
CACHE = ROOT / "data" / "cache" / "wf_prices"
FIRST_OOS_YEAR = 2011
TRAIN_START = "2005-01-01"
BASE_BPS, STRESS_BPS = 5.0, 15.0


# ----------------------------------------------------------------------------------------------
# data
# ----------------------------------------------------------------------------------------------

def download(tickers: list[str], start: str, end: str) -> dict[str, pd.DataFrame]:
    """Split- and dividend-adjusted daily OHLCV from yfinance, cached as parquet for a day."""
    import yfinance as yf
    CACHE.mkdir(parents=True, exist_ok=True)
    import hashlib
    key = CACHE / (hashlib.sha1(",".join([*sorted(tickers), start, end]).encode()).hexdigest()[:12] + ".parquet")
    if key.exists():
        raw = pd.read_parquet(key)
    else:
        raw = yf.download(tickers, start=start, end=end, auto_adjust=True, progress=False, group_by="column",
                          threads=True)
        try:
            raw.to_parquet(key)
        except Exception:
            pass
    panel = {}
    for f in ["Open", "High", "Low", "Close", "Volume"]:
        df = raw[f] if isinstance(raw.columns, pd.MultiIndex) else raw[[f]].rename(columns={f: tickers[0]})
        panel[f.lower()] = df.reindex(columns=tickers).sort_index()
    missing = [t for t in tickers if panel["close"][t].dropna().empty]
    if missing:
        print(f"  no data for: {', '.join(missing)}")
    return panel


def real_panels(start: str, end: str) -> dict[str, dict]:
    etf = download(ps.ETF_UNIVERSE + ["^VIX"], start, end)
    first = etf["close"].apply(lambda c: c.first_valid_index())
    print("  ETF data starts: " + ", ".join(f"{t} {d.date()}" for t, d in first.items() if d is not None))
    etf["aux"] = etf["close"][["^VIX"]].copy()
    for k in ["open", "high", "low", "close", "volume"]:
        etf[k] = etf[k].drop(columns=["^VIX"])
    stocks = download(ps.STOCKS_2005 + ["SPY"], start, end)
    stocks["aux"] = stocks["close"][["SPY"]].copy()
    for k in ["open", "high", "low", "close", "volume"]:
        stocks[k] = stocks[k].drop(columns=["SPY"])
    return {"etf": etf, "stocks": stocks}


def synthetic_panels(seed: int = 0) -> dict[str, dict]:
    from app.services.backtester import synthetic

    def build(names, s):
        frames = {t: synthetic.make_ohlcv(n=5800, seed=s + i, start="2003-01-02") for i, t in enumerate(names)}
        return {k: pd.DataFrame({t: f[k] for t, f in frames.items()}) for k in ["open", "high", "low", "close", "volume"]}

    etf = build(ps.ETF_UNIVERSE, seed)
    etf["aux"] = pd.DataFrame({"^VIX": 15 + 10 * etf["close"]["SPY"].pct_change().rolling(20).std().fillna(0.01) * 100})
    stocks = build(ps.STOCKS_2005, seed + 100)
    stocks["aux"] = etf["close"][["SPY"]]
    return {"etf": etf, "stocks": stocks}


# ----------------------------------------------------------------------------------------------
# evaluation
# ----------------------------------------------------------------------------------------------

def evaluate(panels, last_year: int):
    rows, oos_daily = [], {}
    for cand in ps.CANDIDATES:
        panel = panels[cand.universe]
        base = walk_forward(panel, cand, FIRST_OOS_YEAR, last_year, BASE_BPS, train_start=TRAIN_START)
        # same yearly picks as the base run, charged triple costs
        stress = walk_forward(panel, cand, FIRST_OOS_YEAR, last_year, STRESS_BPS, train_start=TRAIN_START,
                              fixed_choices=base.chosen)
        if base.oos.empty:
            print(f"  {cand.name}: no out-of-sample years")
            continue
        o = base.oos
        m = metrics(o["net"], o["exposure"], o["turnover"])
        ms = metrics(stress.oos["net"])
        mid = o.index[len(o) // 2]
        h1, h2 = metrics(o.loc[:mid, "net"]), metrics(o.loc[mid:, "net"])
        median_param = float(np.median(list(base.per_param_oos.values())))
        # hindsight: the single best setting over the whole span, as a plain backtest would pick it
        span = slice(pd.Timestamp(TRAIN_START), o.index[-1])
        hind = {k: metrics(df.loc[span, "net"]) for k, df in base.per_param_full.items()}
        hk = max(hind, key=lambda k: hind[k]["sharpe"] if np.isfinite(hind[k]["sharpe"]) else -9)
        passed = (m["sharpe"] >= 0.4 and ms["cagr"] > 0 and h1["cagr"] > 0 and h2["cagr"] > 0 and median_param > 0)
        last_params = base.chosen[max(base.chosen)]
        rows.append({
            "strategy": cand.name, "family": cand.family, "universe": cand.universe, "note": cand.note,
            "oos_cagr": m["cagr"], "oos_sharpe": m["sharpe"], "oos_max_dd": m["max_dd"], "oos_vol": m["vol"],
            "oos_exposure": m["exposure"], "oos_turnover": m["turnover"], "oos_pos_years": m["pos_years"],
            "oos_cagr_15bp": ms["cagr"], "oos_cagr_h1": h1["cagr"], "oos_cagr_h2": h2["cagr"],
            "median_param_cagr": median_param, "hindsight_params": hk,
            "hindsight_cagr": hind[hk]["cagr"], "hindsight_sharpe": hind[hk]["sharpe"],
            "params_now": last_params, "param_changes": sum(
                1 for a, b in zip(list(base.chosen.values()), list(base.chosen.values())[1:]) if a != b),
            "pass": bool(passed), "added_later": cand.name in ps.ADDED_AFTER_FIRST_RUN,
        })
        oos_daily[cand.name] = o["net"]
        print(f"  {cand.name:22s} OOS CAGR {m['cagr']*100:+6.1f}%  Sharpe {m['sharpe']:.2f}  "
              f"DD {m['max_dd']*100:6.1f}%  {'PASS' if passed else 'fail'}")
    return rows, pd.DataFrame(oos_daily)


def benchmarks(panels, oos_index) -> list[dict]:
    out = []
    span = (oos_index[0], oos_index[-1])
    etf = panels["etf"]
    for name, panel, cols in [("SPY buy & hold", etf, ["SPY"]),
                              ("60/40 SPY/IEF", etf, None),
                              ("Equal-weight 2005 stocks", panels["stocks"], None)]:
        if name == "60/40 SPY/IEF":
            w = ps._zero(etf)
            w["SPY"], w["IEF"] = 0.6, 0.4
            w = w.where(ps.month_end_mask(etf["close"].index), np.nan).ffill().fillna(0.0)
        else:
            w = ps.buy_and_hold_equal(panel, cols)
        r = portfolio_returns(panel, w, BASE_BPS).loc[span[0]:span[1]]
        m = metrics(r["net"], r["exposure"])
        out.append({"benchmark": name, **m})
    return out


def pct(x):
    return "-" if x is None or not np.isfinite(x) else f"{x * 100:+.1f}%"


def md_tables(rows, bench, oos, label):
    rows = sorted(rows, key=lambda r: (not r["pass"], -r["oos_sharpe"]))
    a = [f"### Walk-forward out-of-sample, {label}",
         f"OOS {oos.index[0].date()} to {oos.index[-1].date()}, settings re-picked each year from earlier years only, "
         f"next-open fills, {BASE_BPS:g} bp/side",
         "",
         "| Strategy | Pass | OOS CAGR | OOS Sharpe | Max DD | In market | CAGR @15bp | 1st half | 2nd half | Median setting | Hindsight CAGR / Sharpe |",
         "|" + "---|" * 11]
    for r in rows:
        a.append(f"| {r['strategy']}{'†' if r['added_later'] else ''} | {'yes' if r['pass'] else 'no'} | {pct(r['oos_cagr'])} | {r['oos_sharpe']:.2f} | "
                 f"{pct(r['oos_max_dd'])} | {r['oos_exposure'] * 100:.0f}% | {pct(r['oos_cagr_15bp'])} | "
                 f"{pct(r['oos_cagr_h1'])} | {pct(r['oos_cagr_h2'])} | {pct(r['median_param_cagr'])} | "
                 f"{pct(r['hindsight_cagr'])} / {r['hindsight_sharpe']:.2f} |")
    if any(r["added_later"] for r in rows):
        a += ["", "† added after the first real-price run of the other strategies, judged by the same rule."]
    b = ["### Benchmarks over the same OOS span", "", "| Benchmark | CAGR | Sharpe | Max DD |", "|---|---|---|---|"]
    for x in bench:
        b.append(f"| {x['benchmark']} | {pct(x['cagr'])} | {x['sharpe']:.2f} | {pct(x['max_dd'])} |")
    passing = [r["strategy"] for r in rows if r["pass"]]
    if passing:
        blend = oos[passing].fillna(0).mean(axis=1)
        m = metrics(blend)
        corr = oos[passing].corr().values
        avg_corr = corr[np.triu_indices_from(corr, 1)].mean() if len(passing) > 1 else float("nan")
        b.append(f"| Equal blend of the {len(passing)} passing strategies* | {pct(m['cagr'])} | {m['sharpe']:.2f} | "
                 f"{pct(m['max_dd'])} |")
        b.append("")
        b.append(f"*Picked using the OOS results, so this row is optimistic. Average pairwise correlation "
                 f"of their daily returns: {avg_corr:.2f}.")
    c = ["### Settings in use now (chosen on all years before this one)", "",
         "| Strategy | Settings | Times the pick changed |", "|---|---|---|"]
    for r in rows:
        c.append(f"| {r['strategy']} | {', '.join(f'{k}={v}' for k, v in r['params_now'].items())} | {r['param_changes']} |")
    return "\n".join(a), "\n".join(b), "\n".join(c)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2003-01-01")
    ap.add_argument("--end", default=str(date.today()))
    ap.add_argument("--synthetic", action="store_true")
    args = ap.parse_args()
    warnings.filterwarnings("ignore")

    if args.synthetic:
        panels, label, last_year = synthetic_panels(), "synthetic prices (code check, not evidence)", 2025
    else:
        panels, label, last_year = real_panels(args.start, args.end), "real prices (Yahoo)", pd.Timestamp(args.end).year
    print(f"Walk-forward lab: {len(ps.CANDIDATES)} candidates, {label}")
    rows, oos = evaluate(panels, last_year)
    bench = benchmarks(panels, oos.index)
    t1, t2, t3 = md_tables(rows, bench, oos, label)
    print("\n" + t1 + "\n\n" + t2 + "\n\n" + t3)

    OUT.mkdir(parents=True, exist_ok=True)
    stem = "synthetic" if args.synthetic else "real"
    (OUT / f"{stem}_1_oos.md").write_text(t1 + "\n")
    (OUT / f"{stem}_2_benchmarks.md").write_text(t2 + "\n")
    (OUT / f"{stem}_3_settings.md").write_text(t3 + "\n")
    (OUT / f"{stem}.json").write_text(json.dumps({"label": label, "rows": rows, "benchmarks": bench}, indent=2,
                                                 default=str))
    oos.to_csv(OUT / f"{stem}_oos_daily.csv")
    print(f"\nsaved under {OUT}")


if __name__ == "__main__":
    main()
