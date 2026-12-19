"""
Research: candidate fourth sleeves for the risk-managed blend.

    cd backend; python ../scripts/research_candidates.py

RULES, FIXED BEFORE THE FIRST RUN (2026-12-08). Not to be tuned after seeing results.

Common to all: data and costs as in the blend backtest (Alpaca daily bars 2016-01 to 2026-12-04; stocks 5 bp
per side, ETFs 1 bp per side, 0.5%/yr borrow on shorts); decisions at close t fill at close t + 1; stock books
beta-neutral and scaled to 12% volatility exactly like momentum 6a (core.vol_scaled), so only the signal
differs.

C1 Cross-asset trend (Moskowitz, Ooi & Pedersen 2012). ETFs SPY EFA EEM IEF TLT GLD DBC UUP. At each
   month-end: position sign = sign of the asset's 252-day return; size 40% / its annualized 63-day
   volatility, divided by the number of assets; then vol-scaled to 12%.
C2 Betting against beta (Frazzini & Pedersen 2014). At each month-end, in the 1,000 most-traded stocks at
   $5+: long the lowest decile of shrunk 252-day beta, short the highest decile, legs sized 1/beta so the
   book is beta-neutral at 2x gross; then vol-scaled to 12%.
C3 Weekly residual reversal (Lehmann 1990; Jegadeesh 1990). Every 5th session, same universe: residual =
   5-day return - shrunk beta x SPY's 5-day return; long the lowest decile, short the highest, beta-neutral,
   vol-scaled to 12%.
C4 Intraday momentum (Gao, Han, Li & Zhou 2018). SPY and QQQ, each day: sign of the return from the prior
   close to the 10:00 bar's close; hold that direction from the open of the bar 30 minutes before the close
   to the official close, 1x capital; average of the two legs.

PASS MARKS (all four needed; passing makes a candidate worth a pre-registered paper test, not adoption):
  1. Standalone net Sharpe >= 0.3 both before 2024 and from 2024 on.
  2. Standalone net return still > 0 with costs doubled.
  3. Added as a fourth sleeve to the R1 blend (same inverse-vol rule), blend Sharpe rises by >= 0.05 and its
     max drawdown is no worse, over the common window.
  4. Correlation of daily returns with the current blend <= 0.3.

Four candidates are tested on history that has already been studied, so a pass can still be luck: the
blend's Sharpe has a standard error of about 0.35 over this window.
"""
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from blend_backtest import load  # noqa: E402

from app.services.blend import core, data, pipeline  # noqa: E402
from app.services.blend import params as P  # noqa: E402

END = date(2026, 12, 4)
SPLIT = date(2024, 1, 1)
ETFS = ["SPY", "EFA", "EEM", "IEF", "TLT", "GLD", "DBC", "UUP"]
OUT = data.CACHE / "research"


def beta_neutral_legs(d: core.StockData, spy: np.ndarray, t: int, longs: np.ndarray, shorts: np.ndarray) -> np.ndarray:
    """Long and short legs sized 1/beta (zero ex-ante beta), together 2x gross (as core.beta_neutral_targets)."""
    weights = np.zeros(len(d.symbols))
    if len(longs) == 0 or len(shorts) == 0:
        return weights
    beta_long = core.shrunk_betas(d, spy, t, longs).mean()
    beta_short = core.shrunk_betas(d, spy, t, shorts).mean()
    scale = 2 / (1 / beta_long + 1 / beta_short)
    weights[longs] = scale / beta_long / len(longs)
    weights[shorts] = -scale / beta_short / len(shorts)
    return weights


def deciles(universe: np.ndarray, score: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(lowest decile, highest decile) of `score` over `universe`; ties broken by symbol order."""
    valid = universe[np.isfinite(score[universe])]
    order = valid[np.lexsort((valid, score[valid]))]
    count = len(order) // P.BUCKETS
    return order[:count], order[len(order) - count:]


def bab_targets(d, spy, t):
    universe = core.liquid_universe(d, t)
    beta = np.full(len(d.symbols), np.nan)
    beta[universe] = core.shrunk_betas(d, spy, t, universe)
    low, high = deciles(universe, beta)
    return beta_neutral_legs(d, spy, t, low, high)


def reversal_targets(d, spy, t):
    universe = core.liquid_universe(d, t)
    beta = np.full(len(d.symbols), np.nan)
    beta[universe] = core.shrunk_betas(d, spy, t, universe)
    spy5 = np.prod(1 + spy[t - 4:t + 1]) - 1
    residual = d.close[t] / d.close[t - 5] - 1 - beta * spy5
    losers, winners = deciles(universe, residual)
    return beta_neutral_legs(d, spy, t, losers, winners)


def trend_targets(d, t):
    weights = np.zeros(len(d.symbols))
    for k in range(len(d.symbols)):
        past, now = d.close[t - 252, k], d.close[t, k]
        window = d.returns[t - 62:t + 1, k]
        if not (np.isfinite(past) and np.isfinite(now) and np.isfinite(window).all()):
            continue
        sigma = window.std(ddof=1) * np.sqrt(P.TRADING_DAYS)
        weights[k] = np.sign(now / past - 1) * 0.40 / sigma / len(d.symbols)
    return weights


def stock_book(base: dict, d: core.StockData, cost: float, dates: list) -> tuple[pd.DataFrame, core.BlendSleeve]:
    scaled, _ = core.vol_scaled(base, d, cost=cost)
    frame = core.run_book(scaled, d, cost=cost).frame()
    exposure = core.exposure_after_close(
        {d.days[t + 1]: float(np.abs(w).sum()) for t, w in scaled.items() if t + 1 < len(d.days)}, dates)
    return frame, core.BlendSleeve(core.by_date(frame), exposure, cost)


def intraday_momentum(grids: dict[str, core.MinuteGrid], cost: float) -> pd.DataFrame:
    legs = []
    for grid in grids.values():
        rows = []
        for day in range(1, len(grid.days)):
            last = grid.last_minute(day)
            prior = grid.close[day - 1, grid.last_minute(day - 1)]
            signal = grid.close[day, 29] / prior - 1
            entry, exit_ = grid.open[day, last - 29], grid.official_close[day]
            if not (np.isfinite(signal) and np.isfinite(entry)) or signal == 0:
                rows.append((grid.days[day], 0.0, 0.0, 0.0, 0))
                continue
            gross = np.sign(signal) * (exit_ / entry - 1)
            rows.append((grid.days[day], gross, gross - 2 * cost, 2.0, 2))
        legs.append(pd.DataFrame(rows, columns=["date", "gross", "net", "turnover", "orders"]).set_index("date"))
    frame = sum(legs) / len(legs)
    frame["orders"] = sum(leg["orders"] for leg in legs)
    return frame


def main() -> None:
    md = load(END)
    dates = md.spy_dates
    sleeves = pipeline.build_sleeves(md)
    base_blend, _ = pipeline.run_blend(sleeves)
    spy_on = dict(zip(dates, sleeves.spy_return))
    stocks, spy_return = md.stocks, sleeves.spy_return
    stock_spy = pipeline.stock_spy_returns(stocks, dates, spy_return)

    etf_close = np.column_stack([
        data.daily_closes(s, date.fromisoformat(P.DAILY_START), END, "all").reindex(dates).to_numpy() for s in ETFS])
    etfs = core.StockData.from_matrices(dates, ETFS, etf_close, etf_close, np.ones_like(etf_close))
    month_ends = core.month_end_days(stocks)
    weekly = list(range(P.LOOKBACK + 5, len(stocks.days) - 1, 5))

    def build(name: str, multiple: float) -> tuple[pd.DataFrame, core.BlendSleeve]:
        stock_cost, etf_cost = P.STOCK_COST * multiple, P.ETF_COST * multiple
        if name == "C1 cross-asset trend":
            return stock_book({t: trend_targets(etfs, t) for t in core.month_end_days(etfs)}, etfs, etf_cost, dates)
        if name == "C2 betting against beta":
            return stock_book({t: bab_targets(stocks, stock_spy, t) for t in month_ends}, stocks, stock_cost, dates)
        if name == "C3 weekly residual reversal":
            return stock_book({t: reversal_targets(stocks, stock_spy, t) for t in weekly}, stocks, stock_cost, dates)
        frame = intraday_momentum(md.grids, etf_cost)
        return frame, core.BlendSleeve(core.by_date(frame), dict.fromkeys(dates, 0.0), 0.0)

    names = ["C1 cross-asset trend", "C2 betting against beta", "C3 weekly residual reversal", "C4 intraday momentum"]
    first_rebalance = min(sleeves.vol_weights)
    rows, yearly, verdicts = [], {}, []
    for name in names:
        frame, sleeve = build(name, 1.0)
        doubled, _ = build(name, 2.0)
        blend4, _ = core.blend_frame({**sleeves.blend, name: sleeve}, dates, sleeves.month_end, first_rebalance,
                                     sleeves.last_complete, lag=P.BLEND_LAG, window=P.BLEND_WINDOW)
        start = blend4.index[0]

        def window(f: pd.DataFrame) -> pd.DataFrame:
            return f[(f.index >= start) & (f.index <= END)].sort_index()

        alone, alone2, base, new = window(frame), window(doubled), window(base_blend), window(blend4)
        s_all = core.risk_summary(alone, spy_on)
        s_before = core.risk_summary(alone[alone.index < SPLIT], spy_on)
        s_after = core.risk_summary(alone[alone.index >= SPLIT], spy_on)
        s_double = core.risk_summary(alone2, spy_on)
        b_base, b_new = core.risk_summary(base, spy_on), core.risk_summary(new, spy_on)
        corr = {k: float(np.corrcoef(alone["net"], window(v)["net"].reindex(alone.index))[0, 1])
                for k, v in {"blend": base_blend, "noise": sleeves.noise, "vol_spy": sleeves.vol_spy,
                             "momentum": sleeves.momentum}.items()}
        checks = {
            "Sharpe >= 0.3 both halves": s_before["net_sharpe"] >= 0.3 and s_after["net_sharpe"] >= 0.3,
            "positive at 2x costs": s_double["net_cagr"] > 0,
            "blend Sharpe +0.05, drawdown no worse": (b_new["net_sharpe"] >= b_base["net_sharpe"] + 0.05
                                                     and b_new["max_dd"] >= b_base["max_dd"]),
            "correlation with blend <= 0.3": corr["blend"] <= 0.3,
        }
        verdicts.append((name, checks))
        rows.append({"candidate": name, "from": start, "return": s_all["net_cagr"], "vol": s_all["vol"],
                     "sharpe": s_all["net_sharpe"], "sharpe <2024": s_before["net_sharpe"],
                     "sharpe 2024+": s_after["net_sharpe"], "max dd": s_all["max_dd"],
                     "return 2x costs": s_double["net_cagr"], "turnover/yr": s_all["turnover_annual"],
                     "beta": s_all["beta_spy"], **{f"corr {k}": v for k, v in corr.items()},
                     "blend sharpe": b_base["net_sharpe"], "blend+ sharpe": b_new["net_sharpe"],
                     "blend dd": b_base["max_dd"], "blend+ dd": b_new["max_dd"],
                     "blend return": b_base["net_cagr"], "blend+ return": b_new["net_cagr"]})
        yearly[name] = (1 + alone["net"]).groupby([d.year for d in alone.index]).prod() - 1

    table = pd.DataFrame(rows).set_index("candidate")
    OUT.mkdir(parents=True, exist_ok=True)
    table.to_csv(OUT / "candidates.csv")
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 40)
    pct = lambda v: f"{v:.1%}"  # noqa: E731
    two = lambda v: f"{v:.2f}"  # noqa: E731
    print("\nSTANDALONE (net of costs)")
    print(table[["from", "return", "vol", "sharpe", "sharpe <2024", "sharpe 2024+", "max dd", "return 2x costs",
                 "turnover/yr", "beta"]].to_string(formatters={
        "return": pct, "vol": pct, "sharpe": two, "sharpe <2024": two, "sharpe 2024+": two, "max dd": pct,
        "return 2x costs": pct, "turnover/yr": "{:.0f}x".format, "beta": two}))
    print("\nCORRELATION OF DAILY RETURNS")
    print(table[[c for c in table if c.startswith("corr")]].round(2).to_string())
    print("\nBLEND WITHOUT -> WITH THE CANDIDATE (same window)")
    print(table[["blend return", "blend+ return", "blend sharpe", "blend+ sharpe", "blend dd", "blend+ dd"]]
          .to_string(formatters={"blend return": pct, "blend+ return": pct, "blend sharpe": two,
                                 "blend+ sharpe": two, "blend dd": pct, "blend+ dd": pct}))
    print("\nCALENDAR-YEAR RETURNS")
    print(pd.DataFrame(yearly).map(pct).to_string())
    print("\nVERDICT (pass marks fixed in advance)")
    for name, checks in verdicts:
        print(f"{'PASS' if all(checks.values()) else 'fail'}  {name}: "
              + "; ".join(f"{'ok' if ok else 'NO'} {rule}" for rule, ok in checks.items()))


if __name__ == "__main__":
    main()
