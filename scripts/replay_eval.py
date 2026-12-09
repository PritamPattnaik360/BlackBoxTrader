"""
Judge rules on history. Written before any long-history result was seen, so the tests below are fixed:

  H1  4-6% ATR stocks reverse: at 10:00 ET buy the weakest 30% on the momentum score, short the strongest 30%, exit 15:50.
  H2  Stocks over 6% ATR continue: the opposite trade.
  Both on every liquid stock (primary) and on the bot's own scan list (the population the lead came from).

  Shorts: the bot's mirror-image day-trade rule under four market checks, all fixed in advance.
    current    today's slow SPY trend + VIX vote says "bear"
    fast       SPY closed below its 20-day average AND fell more than 2% over 5 days
    intraday   SPY is down at least 1% on the day at the scan
    any        any of the three

A rule passes only via intraday_replay.passes_gate on HOLDOUT days. Oct 9 - Nov 6 2026 is never evidence.

    cd backend; python ../scripts/replay_eval.py
"""
import json
import pickle
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.backtester import intraday_replay as ir  # noqa: E402
from app.services.strategy import market_bias  # noqa: E402

BASE = ROOT / "data" / "cache" / "replay"
PANEL = BASE / "panel"
ET = "America/New_York"
PERIODS = {"development": ir.DEVELOPMENT, "holdout": ir.HOLDOUT, "lead window": ir.LEAD_WINDOW}
RISK_OFF = -0.01
report: dict = {}


def load_panel(name: str) -> pd.DataFrame:
    return pd.concat([pd.read_parquet(p) for p in sorted((PANEL / name).glob("*.parquet"))], ignore_index=True)


def live_thresholds() -> dict:
    con = sqlite3.connect(ROOT / "backend" / "blackbox.db")
    out = {}
    for name, default in (("buy_signal_threshold", 0.30), ("sell_signal_threshold", -0.30)):
        row = con.execute("select value from adaptive_param where name=? order by id desc limit 1", (name,)).fetchone()
        out[name] = float(row[0]) if row else default
    return out


def add_scores(scans: pd.DataFrame) -> pd.DataFrame:
    """The live blend (signal_combiner), with news at 0 because it can't be rebuilt from history."""
    th = live_thresholds()
    report["thresholds"] = th
    scans["score"] = 0.0
    scans["buy_thr"] = 0.0
    scans["sell_thr"] = 0.0
    for bias, g in scans.groupby("bias"):
        profile = market_bias.get_profile(bias)
        w = profile.intraday_weights
        score = (w["intraday"] * g.intraday + w["momentum"] * g.momentum + w["mean_reversion"] * g.mean_reversion
                 + w["technical"] * g.technical + w["trendlines"] * g.trendlines).clip(-1, 1)
        buy = min(0.70, max(0.10, th["buy_signal_threshold"] + profile.buy_thr_adj))
        sell = min(-0.08, max(-0.60, th["sell_signal_threshold"] + profile.sell_thr_adj))
        breakout = (g.rvol >= 1.5) & ((g.intraday > 0) == (score > 0)) & (g.intraday != 0)
        scans.loc[g.index, "score"] = score
        scans.loc[g.index, "buy_thr"] = np.where(breakout, buy * 0.7, buy)
        scans.loc[g.index, "sell_thr"] = np.where(breakout, sell * 0.7, sell)
    return scans


class Bars:
    def __init__(self):
        self.cache = {}

    def session(self, ticker: str, day):
        if ticker not in self.cache:
            df = pd.read_parquet(BASE / "m5" / f"{ticker}.parquet", columns=["open", "high", "low"]).astype("float64")
            days = np.array(df.index.tz_convert(ET).date)
            edges = np.flatnonzero(np.r_[True, days[1:] != days[:-1], True])
            self.cache[ticker] = (df.open.values, df.high.values, df.low.values,
                                  {days[a]: (a, b) for a, b in zip(edges[:-1], edges[1:])})
        o, h, l, idx = self.cache[ticker]
        a, b = idx[day]
        return o[a:b], h[a:b], l[a:b]


def spy_tables():
    df = pd.read_parquet(BASE / "m5" / "SPY.parquet", columns=["open"]).astype("float64")
    et = df.index.tz_convert(ET)
    s = pd.Series(df.open.values, index=pd.MultiIndex.from_arrays([et.date, et.hour * 60 + et.minute], names=["day", "minute"]))
    return s[~s.index.duplicated()]


def replay(rows: pd.DataFrame, bars: Bars, side: str, stop_atr: float | None, rr: float | None) -> pd.DataFrame:
    """First qualifying signal per ticker per day, in time order within each day."""
    first = rows.sort_values(["day", "minute"]).drop_duplicates(["ticker", "day"])
    out = []
    for r in first.itertuples():
        o, h, l = bars.session(r.ticker, r.day)
        stop = stop_atr * r.atr if stop_atr else None
        tgt = stop * rr if (stop and rr) else None
        t = ir.simulate_trade(o, h, l, int(r.entry_bar), int(r.flat_bar), side, stop, tgt)
        if t:
            out.append(dict(day=r.day, minute=r.minute, ticker=r.ticker, ret=t.ret, gross=t.gross, reason=t.reason))
    return pd.DataFrame(out, columns=["day", "minute", "ticker", "ret", "gross", "reason"])


def account_series(trades: pd.DataFrame, sessions: list) -> pd.Series:
    """Daily account return at the live limits: 10% a position, 60% invested, so the first 6 trades."""
    daily = trades.sort_values(["day", "minute"]).groupby("day").ret.apply(lambda r: ir.portfolio_day(r.values))
    return daily.reindex(sessions).fillna(0.0)


def period_table(series: pd.Series) -> dict:
    return {name: ir.daily_stats(series[ir.in_period(series.index, p)]) for name, p in PERIODS.items()}


def fmt(st: dict) -> str:
    if st["mean_bps"] is None:
        return f"days {st['days']:4d}  (too few)"
    t = f"{st['t']:+5.2f}" if st["t"] is not None else "  n/a"     # no trades in the window: every day is 0
    return f"days {st['days']:4d}  {st['mean_bps']:+7.1f} bps/day  t {t}  hit {st['hit']:.0%}  worst {st['worst_pct']:+6.2f}%"


def pair_account(pair: pd.Series, sessions: list) -> pd.Series:
    """A $1 long + $1 short pair as an account return at the live 60% invested limit (30% a side).
    Days the rule couldn't trade count as 0, the same way account_series treats them."""
    return pair.reindex(sessions).fillna(0.0) * 0.30


def show(label: str, series: pd.Series, baseline: pd.Series | None = None, gate_series: pd.Series | None = None) -> dict:
    tab = period_table(series)
    print(f"\n  {label}")
    for name in PERIODS:
        print(f"    {name:12s} {fmt(tab[name])}")
    years = ir.yearly_means(series)
    print("    by year (bps/day): " + "  ".join(f"{y}:{v:+.1f}" for y, v in years.items()))
    ok, why = ir.passes_gate(series if gate_series is None else gate_series, baseline)
    print(f"    GATE: {'PASS' if ok else 'FAIL'} - {'; '.join(why)}")
    report[label] = dict(periods=tab, years=years, passes=ok, why=why)
    return tab


def calibrate(scans: pd.DataFrame, plan: dict) -> None:
    """Does the replay reproduce what the live bot really computed on Oct 9 - Nov 6?"""
    print("\n== 1. CALIBRATION: replay vs what the live bot stored, same ticker and time")
    con = sqlite3.connect(ROOT / "backend" / "blackbox.db")
    rows = con.execute("select created_at,ticker,raw_headlines from signal where created_at>='2026-10-09'").fetchall()
    keep = []
    for created, ticker, raw in rows:
        try:
            q = json.loads(raw).get("_quant") if raw else None
        except Exception:
            continue
        if q and q.get("mode") == "intraday":
            keep.append(dict(t=created, ticker=ticker, **{f"live_{k}": q.get(k) for k in
                             ("intraday", "intraday_vwap", "intraday_orb", "rvol", "momentum", "mean_reversion", "technical", "trendlines")},
                             live_bias=q.get("bias")))
    live = pd.DataFrame(keep)
    t = pd.to_datetime(live.t, utc=True).dt.tz_convert(ET)
    live["day"] = t.dt.date
    live["minute"] = ((t.dt.hour * 60 + t.dt.minute + 7) // 15) * 15
    live = live.sort_values("t").drop_duplicates(["ticker", "day", "minute"], keep="last")
    j = live.merge(scans, on=["ticker", "day", "minute"], how="inner")
    print(f"  matched {len(j):,} of {len(live):,} stored signals on the replay's scan grid")
    pairs = [("intraday_vwap", "vwap"), ("intraday_orb", "orb"), ("intraday", "intraday"), ("rvol", "rvol"),
             ("momentum", "momentum"), ("technical", "technical"), ("trendlines", "trendlines"), ("mean_reversion", "mean_reversion")]
    cal = {}
    for a, b in pairs:
        x, y = j[f"live_{a}"].astype(float), j[b].astype(float)
        c = x.corr(y) if x.std() > 0 and y.std() > 0 else float("nan")
        cal[b] = dict(corr=round(float(c), 3) if c == c else None, mean_abs_diff=round(float((x - y).abs().mean()), 3))
        print(f"    {b:15s} correlation {c:+.3f}   mean difference {cal[b]['mean_abs_diff']:.3f}")
    print(f"    market bias agrees on {(j.live_bias == j.bias).mean():.0%} of rows")
    report["calibration"] = dict(matched=len(j), components=cal, bias_agreement=round(float((j.live_bias == j.bias).mean()), 3))


def cross_section(xs: pd.DataFrame, lo: float, hi: float, reverse: bool, stop: bool = False, cost_per_side: float = 5e-4, scan_list: bool = False,
                  shuffle: bool = False) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Daily pair, long-leg and short-leg net returns for one volatility band at 10:00."""
    g = xs[(xs.atr_pct >= lo) & (xs.atr_pct < hi)]
    if scan_list:
        g = g[g.candidate]
    counts = g.groupby("day").ticker.transform("size")
    g = g[counts >= 6].copy()
    if shuffle:
        g["momentum"] = np.random.default_rng(0).permutation(g.momentum.values)
    g["q"] = g.groupby("day").momentum.rank(pct=True)
    weak, strong = g[g.q <= 0.3], g[g.q >= 0.7]
    long_side, short_side = (weak, strong) if reverse else (strong, weak)
    lcol, scol = ("stop_long", "stop_short") if stop else ("gross_long", None)
    long_leg = long_side.groupby("day")[lcol].mean() - 2 * cost_per_side
    short_leg = (short_side.groupby("day")[scol].mean() if scol else -short_side.groupby("day").gross_long.mean()) - 2 * cost_per_side
    pair = (long_leg + short_leg).dropna()
    return pair, long_leg, short_leg


def main() -> None:
    plan = pickle.load(open(PANEL / "plan.pkl", "rb"))
    sessions = sorted(plan)
    xs, scans = load_panel("xs"), load_panel("scans")
    tickers = xs.ticker.nunique()
    biases = pd.Series([p["bias"] for p in plan.values()]).value_counts().to_dict()
    print(f"sessions {sessions[0]} to {sessions[-1]} ({len(sessions)}), {tickers} tickers, {len(xs):,} cross-section rows, {len(scans):,} scan rows")
    print(f"market bias by day: {biases}")
    report.update(sessions=len(sessions), tickers=tickers, bias_days=biases)
    scans = add_scores(scans)
    calibrate(scans, plan)

    spy = spy_tables()
    prev = pd.Series({d: p["spy_prev_close"] for d, p in plan.items()})
    keys = pd.MultiIndex.from_arrays([scans.day, scans.minute])
    scans["spy_day"] = spy.reindex(keys).values / prev.reindex(scans.day).values - 1
    bars = Bars()

    print("\n== 2. THE CURRENT RULES, replayed (account return at 10% a position, first 6 trades a day)")
    gates = (scans.intraday >= 0.35) & (scans.score >= 0.30) & (scans.vwap >= 0.35) & (scans.spy_day > RISK_OFF)
    rules = {"LIVE rules, today's settings": gates & (scans.score >= scans.buy_thr),
             "LOOSE rules, no adaptive buy bar": gates}
    base_live = None
    for label, mask in rules.items():
        trades = replay(scans[mask], bars, "long", 0.6, 1.2)
        series = account_series(trades, sessions)
        n, win = len(trades), (trades.ret > 0).mean() if len(trades) else 0
        print(f"\n  {label}: {n} trades, {win:.0%} wins, exits {trades.reason.value_counts().to_dict()}")
        show(label, series)
        if base_live is None:
            base_live = series
        bad = (series <= -0.05).sum()
        print(f"    days at or past your -5% limit: {bad}; worst day {series.min():+.2%}")
    report["baseline_trades"] = len(trades)

    print("\n== 3. EXITS on the LOOSE rules (entries with enough trades to compare)")
    for label, (a, r) in {".6ATR/1.2R (live)": (.6, 1.2), ".6ATR/2R": (.6, 2.0), "1ATR/1.2R": (1.0, 1.2), "1ATR/2R": (1.0, 2.0), "hold to flatten": (None, None)}.items():
        show(f"exit {label}", account_series(replay(scans[gates], bars, "long", a, r), sessions))

    print("\n== 4. THE VOLATILITY LEAD (a pair is $1 long and $1 short, costs 5 bps a side on each)")
    for label, lo, hi, rev in (("H1 4-6% ATR reversal", .04, .06, True), ("H2 >6% ATR continuation", .06, 9.0, False)):
        pair, lleg, sleg = cross_section(xs, lo, hi, rev)
        show(f"{label}, every liquid stock", pair, base_live, pair_account(pair, sessions))
        print(f"      long leg  {fmt(ir.daily_stats(lleg))}")
        print(f"      short leg {fmt(ir.daily_stats(sleg))}")
        for tag, kw in ((f"{label}, bot's scan list", dict(scan_list=True)), (f"{label}, with .6ATR stop", dict(stop=True)),
                        (f"{label}, 10 bps a side", dict(cost_per_side=1e-3))):
            variant = cross_section(xs, lo, hi, rev, **kw)[0]
            show(tag, variant, base_live, pair_account(variant, sessions))
        show(f"{label}, momentum shuffled (placebo)", cross_section(xs, lo, hi, rev, shuffle=True)[0])

    print("\n== 5. WHEN WOULD SHORTS RUN? Market checks, using the bot's mirror short rule (.6ATR stop, 1.2R)")
    regime = pd.DataFrame({d: dict(current=p["bias"] == "bear", fast=(p["spy_vs_20dma"] < 0) and (p["spy_5d"] < -0.02)) for d, p in plan.items()}).T
    report["regime_days"] = {k: int(regime[k].sum()) for k in regime}
    print(f"  days flagged: {report['regime_days']} of {len(regime)}")
    current = scans.day.map(regime.current).astype(bool)
    fast = scans.day.map(regime.fast).astype(bool)
    intra = scans.spy_day <= RISK_OFF
    short = (scans.intraday <= -0.35) & (scans.score <= -0.30) & (scans.vwap <= -0.35)
    longs = gates.copy()
    for label, m in (("current", current), ("fast", fast), ("intraday", intra), ("any", current | fast | intra), ("no check, every day", pd.Series(True, index=scans.index))):
        s_trades = replay(scans[short & m], bars, "short", 0.6, 1.2)
        s = account_series(s_trades, sessions)
        print(f"\n  shorts when {label}: {len(s_trades)} trades, {(s_trades.ret > 0).mean() if len(s_trades) else 0:.0%} wins")
        show(f"shorts when {label}", s, None)
        print(f"    days at or past your -5% limit: {(s <= -0.05).sum()}; worst day {s.min():+.2%}")
    for label, m in (("current", current), ("fast", fast)):
        lt = replay(scans[(scans.intraday >= 0.35) & (scans.score >= 0.30) & (scans.vwap >= 0.35) & m], bars, "long", 0.6, 1.2)
        print(f"\n  for comparison, LONGS on '{label}' days: {len(lt)} trades, avg {1e4 * lt.ret.mean() if len(lt) else 0:+.1f} bps a trade")

    out = BASE / "report.json"
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f"\nreport saved: {out}")


if __name__ == "__main__":
    main()
