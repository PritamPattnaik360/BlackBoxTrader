"""
Round-two strategies on 1996-2004, with index funds standing in for ETFs. Rules: docs/strategy_round_two.md.

    cd backend; python ../scripts/round_two_early.py
"""
import json
import sys
import warnings
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import strategy_round_two as study  # noqa: E402
import walk_forward_lab as lab  # noqa: E402

from app.services.backtester.round_two import ROUND_TWO  # noqa: E402
from app.services.backtester.walk_forward import metrics, portfolio_returns  # noqa: E402

FUNDS = {"VFINX": "SPY", "VWIGX": "EFA", "VEIEX": "EEM", "VFITX": "IEF", "VUSTX": "TLT", "VGSIX": "VNQ"}
START, END = "1996-01-01", "2004-12-31"


def main():
    warnings.filterwarnings("ignore")
    close = lab.download(list(FUNDS), "1993-01-01", "2005-01-15")["close"].rename(columns=FUNDS)
    close = close[close["SPY"].notna()]
    print("  fund data starts: " + ", ".join(f"{t} {close[t].first_valid_index():%Y-%m-%d}" for t in close))
    close = close.reindex(columns=lab.ps.ETF_UNIVERSE).astype(float)
    panel = {k: close for k in ("open", "high", "low", "close")} | {"volume": close * np.nan}
    now = {r["strategy"]: r["params_now"] for r in json.loads((lab.OUT / "round_two.json").read_text())}
    ref = study.no_skill({"etf": panel, "stocks": panel})["etf"].loc[START:END]
    spy = portfolio_returns(panel, lab.ps.buy_and_hold_equal(panel, ["SPY"]), lab.BASE_BPS)["net"].loc[START:END]
    m = metrics(ref)
    for name, x in (("60/40", m), ("S&P 500 held", metrics(spy))):
        print(f"  {name:22s} {x['cagr']:+6.1%}  Sharpe {x['sharpe']:.2f}  drop {x['max_dd']:6.1%}")
    rng, rows = np.random.default_rng(0), []
    for cand in ROUND_TWO:
        if cand.universe != "etf":
            continue
        run = portfolio_returns(panel, cand.fn(panel, **now[cand.name]), lab.BASE_BPS).loc[START:END]
        x = metrics(run["net"], run["exposure"])
        works = bool(x["sharpe"] > m["sharpe"] and x["max_dd"] > m["max_dd"])
        p = study.bootstrap_p(run["net"].values, ref.values, rng)
        rows.append({"strategy": cand.name, "params": now[cand.name], "works": works, "p": p, **x})
        print(f"  {cand.name:22s} {x['cagr']:+6.1%}  Sharpe {x['sharpe']:.2f}  drop {x['max_dd']:6.1%}  "
              f"invested {x['exposure']:.0%}  p {p:.3f}  {'WORKS' if works else 'no'}")
    (lab.OUT / "round_two_early.json").write_text(json.dumps({"ref": m, "spy": metrics(spy), "rows": rows}, indent=2))


if __name__ == "__main__":
    main()
