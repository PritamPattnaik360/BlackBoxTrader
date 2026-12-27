"""
Macro news study: rules, pass marks and known weaknesses are in docs/macro_news_study.md.

    cd backend; python ../scripts/macro_news_lab.py

Writes data/cache/walk_forward/macro.json.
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

import walk_forward_lab as lab  # noqa: E402

from app.services.backtester import macro_strategies as ms  # noqa: E402
from app.services.backtester.walk_forward import metrics, open_to_open_returns, portfolio_returns, walk_forward  # noqa: E402
from app.services.market_data import macro_data  # noqa: E402

DRAWS = 2000
MIN_SHIFT = 126


# ---------------------------------------------------------------- Part A: news -> indicators

def newey_west_t(y: np.ndarray, X: np.ndarray, lags: int) -> np.ndarray:
    b = np.linalg.lstsq(X, y, rcond=None)[0]
    e = (y - X @ b)[:, None] * X
    S = e.T @ e
    for k in range(1, lags + 1):
        G = e[k:].T @ e[:-k]
        S += (1 - k / (lags + 1)) * (G + G.T)
    inv = np.linalg.inv(X.T @ X)
    return b / np.sqrt(np.diag(inv @ S @ inv))


def oos_gain(y, X_base, X_full, months, horizon: int, start: str = "2005-01-01") -> float:
    """1 - MSE(with the predictor) / MSE(without), forecasting each month from past months only."""
    err_b, err_f = [], []
    for i in range(len(y)):
        if months[i] < pd.Timestamp(start):
            continue
        tr = slice(0, i - horizon + 1)          # targets that were already complete by month i
        for X, err in ((X_base, err_b), (X_full, err_f)):
            b = np.linalg.lstsq(X[tr], y[tr], rcond=None)[0]
            err.append(y[i] - X[i] @ b)
    return 1 - np.mean(np.square(err_f)) / np.mean(np.square(err_b))


def part_a(raw, spy: pd.Series) -> list[dict]:
    days = pd.bdate_range("1985-01-01", raw["credit"].index[-1])
    k = macro_data.as_known(raw, days)
    news = k["news"].rolling(20).mean()
    epu = k["epu"].rolling(20).mean()
    z = lambda s: (s - s.rolling(1260, min_periods=756).mean()) / s.rolling(1260, min_periods=756).std()  # noqa: E731
    spy = spy.reindex(spy.index.union(days)).ffill().reindex(days)
    month_end = pd.Series(days.month, index=days).ne(pd.Series(days.month, index=days).shift(-1))
    pick = lambda s: s[month_end]  # noqa: E731
    X = pd.DataFrame({"news level": pick(z(news)), "news change": pick(news.diff(63)), "policy uncertainty": pick(z(epu))})
    claims, credit, price = pick(np.log(k["claims"])), pick(k["credit"]), pick(np.log(spy))
    Y = {"claims, next 3 months": (claims.shift(-3) - claims, claims.diff(3), 3),
         "credit spread, next month": (credit.shift(-1) - credit, credit.diff(), 1),
         "SPY, next month": (price.shift(-1) - price, price.diff(), 1)}
    rows = []
    for target, (y, own, h) in Y.items():
        for name in X:
            df = pd.DataFrame({"y": y, "own": own, "x": X[name]}).loc["1990-01-01":].dropna()
            one = np.ones(len(df))
            base = np.column_stack([one, df.own])
            sd = df.x.std()
            full = np.column_stack([one, df.own, df.x / sd])
            t = newey_west_t(df.y.values, full, max(h, 3))[2]
            b = np.linalg.lstsq(full, df.y.values, rcond=None)[0][2]
            gain = oos_gain(df.y.values, base, full, df.index, h)
            rows.append({"target": target, "predictor": name, "months": len(df), "effect_per_sd": float(b),
                         "t": float(t), "oos_gain": float(gain), "leads": bool(abs(t) >= 2.8 and gain > 0)})
    return rows


# ---------------------------------------------------------------- Part B: strategies

def stitched_weights(panel, cand, chosen: dict) -> pd.DataFrame:
    """The walk-forward's held weights (SPY, IEF), indexed by the day they are held from."""
    parts = []
    for year, params in chosen.items():
        w = cand.fn(panel, **params).shift(1)[[ms.RISK, ms.SAFE]].fillna(0.0)
        parts.append(w[w.index.year == year])
    return pd.concat(parts)


def fast_net(w: np.ndarray, r: np.ndarray) -> np.ndarray:
    turnover = np.abs(np.diff(w, axis=0, prepend=np.zeros((1, 2)))).sum(axis=1)
    return (w * r).sum(axis=1) - turnover * lab.BASE_BPS / 1e4


def sharpe(x: np.ndarray) -> float:
    return float(x.mean() / x.std(ddof=1) * np.sqrt(252))


def placebo_p(w: np.ndarray, r: np.ndarray, rng) -> float:
    """Share of randomly time-shifted copies of the weights that do at least as well."""
    actual, n = sharpe(fast_net(w, r)), len(w)
    shifts = rng.integers(MIN_SHIFT, n - MIN_SHIFT, DRAWS)
    return float((1 + sum(sharpe(fast_net(np.roll(w, s, axis=0), r)) >= actual for s in shifts)) / (DRAWS + 1))


def holm(p: list[float]) -> list[float]:
    order, out, worst = np.argsort(p), [0.0] * len(p), 0.0
    for rank, i in enumerate(order):
        worst = max(worst, min(1.0, p[i] * (len(p) - rank)))
        out[i] = worst
    return out


def run_one(panel, cand, last_year):
    base = walk_forward(panel, cand, lab.FIRST_OOS_YEAR, last_year, lab.BASE_BPS, train_start=lab.TRAIN_START)
    stress = walk_forward(panel, cand, lab.FIRST_OOS_YEAR, last_year, lab.STRESS_BPS, train_start=lab.TRAIN_START,
                          fixed_choices=base.chosen)
    o = base.oos
    mid = o.index[len(o) // 2]
    m = metrics(o["net"])
    h1, h2 = metrics(o.loc[:mid, "net"]), metrics(o.loc[mid:, "net"])
    median = float(np.median(list(base.per_param_oos.values())))
    lab_pass = (m["sharpe"] >= 0.4 and metrics(stress.oos["net"])["cagr"] > 0 and h1["cagr"] > 0 and h2["cagr"] > 0
                and median > 0)
    return base, {"cagr": m["cagr"], "vol": m["vol"], "sharpe": m["sharpe"], "max_dd": m["max_dd"],
                  "h1_sharpe": h1["sharpe"], "h2_sharpe": h2["sharpe"],
                  "turnover": float(o["turnover"].sum() / m["years"]), "lab_pass": bool(lab_pass)}


def part_b(panel, last_year: int):
    control, c = run_one(panel, ms.CONTROL, last_year)
    span = control.oos.index
    r = open_to_open_returns(panel).loc[span, [ms.RISK, ms.SAFE]].values
    bench = {"SPY held": metrics(portfolio_returns(panel, lab.ps.buy_and_hold_equal(panel, ["SPY"]), lab.BASE_BPS)
                                 .loc[span, "net"]), "price_trend (no news)": c}
    rng, rows, daily = np.random.default_rng(0), [], {}
    for cand in ms.MACRO_CANDIDATES:
        base, row = run_one(panel, cand, last_year)
        w = stitched_weights(panel, cand, base.chosen).reindex(span)
        static = pd.Series((w.mean().values * r).sum(axis=1), index=span)
        row.update(strategy=cand.name, avg_spy=float(w[ms.RISK].mean()), static_sharpe=metrics(static)["sharpe"],
                   static_cagr=metrics(static)["cagr"], placebo_p=placebo_p(w.values, r, rng),
                   params_now=base.chosen[max(base.chosen)])
        rows.append(row)
        daily[cand.name] = base.oos["net"]
    spy = bench["SPY held"]
    for row, p in zip(rows, holm([x["placebo_p"] for x in rows])):
        row["placebo_p_holm"] = p
        row["checks"] = {"lab rule": row["lab_pass"],
                         "beats SPY": row["sharpe"] > spy["sharpe"] and row["max_dd"] > spy["max_dd"],
                         "beats price trend": row["sharpe"] > c["sharpe"],
                         "beats static mix": row["sharpe"] > row["static_sharpe"],
                         "timing beats luck": p <= 0.05}
        row["improvement"] = all(row["checks"].values())
    return rows, bench, pd.DataFrame(daily)


# ---------------------------------------------------------------- Part C: our own reader vs the Fed's index

def part_c(raw) -> dict:
    from app.services.nlp_engine import headline_tags, sentiment
    days = {}
    for f in sorted((ROOT / "data" / "cache" / "news").glob("*.parquet")):
        heads = pd.read_parquet(f, columns=["headline"]).headline.dropna().drop_duplicates()
        scores = [sentiment.score_text(h) for h in heads if headline_tags.macro_topics(h)]
        if len(scores) >= 5:
            days[pd.Timestamp(f.stem)] = (np.mean(scores), len(scores))
    own = pd.DataFrame.from_dict(days, orient="index", columns=["score", "n"]).asfreq("D")
    both = pd.DataFrame({"own": own.score.rolling(10, min_periods=5).mean(),
                         "fed": raw["news"].rolling(10).mean()}).dropna()
    ch = both.diff(10).dropna()
    level, change = float(both.corr().iloc[0, 1]), float(ch.corr().iloc[0, 1])
    return {"days": len(both), "headlines_per_day": float(own.n.mean()), "corr_level": level, "corr_change": change,
            "useful": level >= 0.5 and change >= 0.3}


def main():
    warnings.filterwarnings("ignore")
    end = date.today()
    panel = lab.real_panels("2003-01-01", str(end))["etf"]
    raw = macro_data.raw_series()
    print("  macro data ends: " + ", ".join(f"{k} {s.index[-1].date()}" for k, s in raw.items()))
    panel["aux"] = macro_data.as_known(raw, panel["close"].index)
    spy_long = lab.download(["SPY", "IEF"], "1993-01-01", str(end))["close"]["SPY"].dropna()

    a = part_a(raw, spy_long)
    print("\nPART A: does news lead the indicators?")
    for x in a:
        print(f"  {x['target']:26s} <- {x['predictor']:19s} effect/sd {x['effect_per_sd']:+.4f}  t {x['t']:+5.2f}  "
              f"forecast gain {x['oos_gain']:+.1%}  {'LEADS' if x['leads'] else '-'}")
    b, bench, daily = part_b(panel, end.year)
    print(f"\nPART B: walk-forward {daily.index[0].date()} to {daily.index[-1].date()}")
    for name, m in bench.items():
        print(f"  {name:22s} CAGR {m['cagr']:+6.1%}  Sharpe {m['sharpe']:.2f}  worst drop {m['max_dd']:6.1%}")
    for x in b:
        failed = [k for k, ok in x["checks"].items() if not ok]
        print(f"  {x['strategy']:22s} CAGR {x['cagr']:+6.1%}  Sharpe {x['sharpe']:.2f} ({x['h1_sharpe']:.2f}/{x['h2_sharpe']:.2f})"
              f"  worst drop {x['max_dd']:6.1%}  SPY {x['avg_spy']:.0%}  static mix {x['static_sharpe']:.2f}"
              f"  p {x['placebo_p']:.3f} (Holm {x['placebo_p_holm']:.3f})  "
              f"{'IMPROVEMENT' if x['improvement'] else 'no: ' + ', '.join(failed)}")
    c = part_c(raw)
    print(f"\nPART C: our reader vs the Fed's index over {c['days']} days ({c['headlines_per_day']:.0f} economy headlines a day): "
          f"levels {c['corr_level']:+.2f}, changes {c['corr_change']:+.2f}  {'USEFUL' if c['useful'] else 'not useful'}")
    lab.OUT.mkdir(parents=True, exist_ok=True)
    (lab.OUT / "macro.json").write_text(json.dumps({"a": a, "b": b, "benchmarks": bench, "c": c}, indent=2, default=str))
    daily.to_csv(lab.OUT / "macro_oos_daily.csv")


if __name__ == "__main__":
    main()
