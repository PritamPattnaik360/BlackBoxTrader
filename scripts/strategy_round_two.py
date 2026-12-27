"""
Walk-forward test of ten more strategies. Rules and pass marks: docs/strategy_round_two.md.

    cd backend; python ../scripts/strategy_round_two.py

Writes data/cache/walk_forward/round_two.json.
"""
import json
import sys
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import macro_news_lab as study  # noqa: E402
import walk_forward_lab as lab  # noqa: E402

from app.services.backtester.round_two import ROUND_TWO  # noqa: E402
from app.services.backtester.walk_forward import metrics, month_end_mask, portfolio_returns  # noqa: E402

DRAWS, BLOCK = 5000, 63


def bootstrap_p(a: np.ndarray, b: np.ndarray, rng) -> float:
    """One-sided p that a's Sharpe is not above b's: paired stationary bootstrap, centred on the observed gap."""
    n, x = len(a), np.column_stack([a, b])
    sharpes = lambda s: s.mean(axis=0) / s.std(axis=0)  # noqa: E731
    gap = np.subtract(*sharpes(x))
    hits = 0
    for _ in range(DRAWS):
        new = rng.random(n) < 1 / BLOCK
        new[0] = True
        starts = np.flatnonzero(new)
        run = np.arange(n) - starts[np.cumsum(new) - 1]
        idx = (rng.integers(0, n, len(starts))[np.cumsum(new) - 1] + run) % n
        hits += np.subtract(*sharpes(x[idx])) - gap >= gap
    return (hits + 1) / (DRAWS + 1)


def no_skill(panels) -> dict[str, pd.Series]:
    etf = panels["etf"]
    w = lab.ps._zero(etf)
    w["SPY"], w["IEF"] = 0.6, 0.4
    w = w.where(month_end_mask(w.index), np.nan).ffill().fillna(0.0)
    return {"etf": portfolio_returns(etf, w, lab.BASE_BPS)["net"],
            "stocks": portfolio_returns(panels["stocks"], lab.ps.buy_and_hold_equal(panels["stocks"]), lab.BASE_BPS)["net"]}


def main():
    warnings.filterwarnings("ignore")
    end = date.today()
    panels = lab.real_panels("2003-01-01", str(end))
    base, rng = no_skill(panels), np.random.default_rng(0)
    rows, daily = [], {}
    for cand in ROUND_TWO:
        run, row = study.run_one(panels[cand.universe], cand, end.year)
        net = run.oos["net"]
        ref = base[cand.universe].reindex(net.index)
        m = metrics(ref)
        row.update(strategy=cand.name, universe=cand.universe, start=str(net.index[0].date()),
                   end=str(net.index[-1].date()), ref_sharpe=m["sharpe"], ref_cagr=m["cagr"], ref_max_dd=m["max_dd"],
                   p=bootstrap_p(net.values, ref.values, rng), params_now=run.chosen[max(run.chosen)])
        row["improvement"] = bool(row["lab_pass"] and row["sharpe"] > m["sharpe"] and row["max_dd"] > m["max_dd"])
        rows.append(row)
        daily[cand.name] = net
    for row, p in zip(rows, study.holm([r["p"] for r in rows])):
        row["p_holm"] = p
        row["proven"] = row["improvement"] and p <= 0.05
    for r in sorted(rows, key=lambda r: -r["sharpe"]):
        verdict = "PROVEN" if r["proven"] else "IMPROVEMENT" if r["improvement"] else "pass" if r["lab_pass"] else "fail"
        print(f"  {r['strategy']:22s} from {r['start'][:4]}  {r['cagr']:+6.1%}  Sharpe {r['sharpe']:.2f} "
              f"({r['h1_sharpe']:.2f}/{r['h2_sharpe']:.2f})  drop {r['max_dd']:6.1%}  | no-skill {r['ref_cagr']:+.1%} "
              f"{r['ref_sharpe']:.2f} {r['ref_max_dd']:.1%}  p {r['p']:.3f} (Holm {r['p_holm']:.2f})  {r['params_now']}  {verdict}")
    (lab.OUT / "round_two.json").write_text(json.dumps(rows, indent=2, default=str))
    pd.DataFrame(daily).to_csv(lab.OUT / "round_two_oos_daily.csv")


if __name__ == "__main__":
    main()
