"""
Attempts to break the 1996-2004 result of round_two_early.py. Chosen AFTER seeing it, so they can only weaken it.

  over cash   Sharpe of returns above 3-month T-bills, in both periods
  +2 days     every trade two sessions later (stale fund prices can fake momentum)
  static mix  a fixed mix with the strategy's own average weights: does the timing add anything?

    cd backend; python ../scripts/round_two_early_checks.py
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

import round_two_early as early  # noqa: E402
import strategy_round_two as study  # noqa: E402
import walk_forward_lab as lab  # noqa: E402

from app.services.backtester.round_two import ROUND_TWO  # noqa: E402
from app.services.backtester.walk_forward import open_to_open_returns, portfolio_returns  # noqa: E402
from app.services.market_data import macro_data  # noqa: E402


def main():
    warnings.filterwarnings("ignore")
    bills = macro_data.parse_fred_csv(macro_data._download("DTB3.csv", macro_data.FRED_URL.format("DTB3"), 1e9)) / 100 / 252
    over = lambda r: (lambda x: x.mean() / x.std() * np.sqrt(252))(r - bills.reindex(r.index, method="ffill"))  # noqa: E731
    fund = lab.download(list(early.FUNDS), "1993-01-01", "2005-01-15")["close"].rename(columns=early.FUNDS)
    fund = fund[fund["SPY"].notna()]
    print("missing fund prices 1997-2004:", fund.loc["1997":"2004"].isna().sum().to_dict())
    fund = fund.reindex(columns=lab.ps.ETF_UNIVERSE).astype(float)
    old = {k: fund for k in ("open", "high", "low", "close", "volume")}
    new = lab.real_panels("2003-01-01", str(date.today()))["etf"]
    now = {r["strategy"]: r["params_now"] for r in json.loads((lab.OUT / "round_two.json").read_text())}
    spans = {"1996-2004": (old, "1996-01-01", "2004-12-31"), "2011-2026": (new, "2011-01-01", str(date.today()))}
    for label, (panel, a, b) in spans.items():
        ref = study.no_skill({"etf": panel, "stocks": panel})["etf"].loc[a:b]
        r = open_to_open_returns(panel)
        print(f"\n{label}: 60/40 over cash {over(ref):.2f}   (frozen settings in both periods)")
        for cand in ROUND_TWO:
            if cand.universe != "etf":
                continue
            w = cand.fn(panel, **now[cand.name])
            net = portfolio_returns(panel, w, 5)["net"].loc[a:b]
            late = portfolio_returns(panel, w.shift(2).fillna(0), 5)["net"].loc[a:b]
            held = w.shift(1).loc[a:b].mean()
            static = (r.loc[a:b] * held).sum(axis=1)
            print(f"  {cand.name:22s} over cash {over(net):5.2f}   +2 days {over(late):5.2f}   static mix {over(static):5.2f}   "
                  + ", ".join(f"{t} {x:.0%}" for t, x in held.nlargest(3).items()))


if __name__ == "__main__":
    main()
