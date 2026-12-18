"""
Strategy lab: published strategies replayed on the same bars and judged by the same gate as the bot.

  1. Benchmarks the bot has to beat: SPY held, SPY with volatility targeting, SPY above its 200-day average.
  2. Stocks-in-play opening-range breakout (Zarattini, Barbon & Aziz, 2024): each morning take the 20
     stocks whose first 5-minute bar traded the most volume relative to their own recent first bars,
     buy above that bar's high if it closed up (sell short below its low if it closed down), stop at
     10% of the 14-day ATR, exit at the close.
  3. SPY last-half-hour momentum: the market's move earlier in the day predicts the last 30 minutes.
     Gao, Han, Li & Zhou (2018) use the first half hour; Baltussen, Da, Lammers & Martens (2021) use
     the whole day up to 15:30.

Honest-replay rules, on top of intraday_replay's:
  * stop orders fill at the trigger price, or the bar's open if it gapped through
  * whether a tight stop also hit inside the entry bar can't be seen in 5-minute bars: the main result
    reads each bar's path the usual way (see `breakout`); worst and best cases are shown as bounds
  * the universe is today's 536 large stocks, so there's survivorship bias in favour of every long rule

    cd backend; python ../scripts/strategy_lab.py
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.backtester import intraday_replay as ir  # noqa: E402

BASE = ROOT / "data" / "cache" / "replay"
ET = "America/New_York"
SLOTS = 78                     # 09:30 .. 15:55 ET bar starts
PERIODS = {"development": ir.DEVELOPMENT, "holdout": ir.HOLDOUT}
START = ir.DEVELOPMENT[0]
report: dict = {}


# ---------------------------------------------------------------- data

def session_matrix(path: Path) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """5-minute bars as (days x 78) arrays, one column per time slot, NaN where a bar is missing."""
    df = pd.read_parquet(path).astype("float64")
    t = df.index.tz_convert(ET)
    slot = np.asarray((t.hour * 60 + t.minute - 570) // 5)
    keep = (slot >= 0) & (slot < SLOTS)
    df, slot, days = df[keep], slot[keep], np.asarray(t.date)[keep]
    uniq, row = np.unique(days, return_inverse=True)
    out = {}
    for col in ("open", "high", "low", "close", "volume"):
        m = np.full((len(uniq), SLOTS), np.nan)
        m[row, slot] = df[col].values
        out[col] = m
    return uniq, out


def last_bar(close: np.ndarray) -> np.ndarray:
    idx = np.where(~np.isnan(close), np.arange(close.shape[1])[None, :], -1)
    return idx.max(axis=1)


def load_daily(ticker: str) -> pd.DataFrame:
    """Per-session facts known before the open: 14-day ATR and volume, prior close."""
    df = pd.read_parquet(BASE / "daily" / f"{ticker}.parquet").astype("float64")
    df.index = pd.Index(df.index.tz_convert(ET).date)
    df = df[~df.index.duplicated()]
    prev = df.close.shift(1)
    tr = pd.concat([df.high - df.low, (df.high - prev).abs(), (df.low - prev).abs()], axis=1).max(axis=1)
    return pd.DataFrame({"atr": tr.rolling(14).mean().shift(1),
                         "vol14": df.volume.rolling(14).mean().shift(1),
                         "prev_close": prev})


# ---------------------------------------------------------------- scoring

def summary(s: pd.Series) -> dict:
    st = ir.daily_stats(s)
    if st["mean_bps"] is None:
        return st
    eq = (1 + s).cumprod()
    sd = float(s.std(ddof=1))
    st.update(ann_ret_pct=round(float(s.mean()) * 252 * 100, 1),
              ann_vol_pct=round(sd * 252 ** 0.5 * 100, 1),
              sharpe=round(float(s.mean()) / sd * 252 ** 0.5, 2) if sd > 0 else None,
              max_dd_pct=round(float((eq / eq.cummax() - 1).min()) * 100, 1))
    return st


def show(label: str, s: pd.Series, gate: bool = True, extra: dict | None = None) -> None:
    print(f"\n  {label}")
    rec = {"periods": {}}
    for name, p in PERIODS.items():
        st = summary(s[ir.in_period(s.index, p)])
        rec["periods"][name] = st
        if st["mean_bps"] is None:
            print(f"    {name:12s} too few days")
            continue
        print(f"    {name:12s} {st['days']:4d} days  {st['mean_bps']:+6.1f} bps/day  t {st['t']:+5.2f}  "
              f"{st['ann_ret_pct']:+6.1f}%/yr  vol {st['ann_vol_pct']:4.1f}%  Sharpe {st['sharpe']:+5.2f}  "
              f"max drawdown {st['max_dd_pct']:+6.1f}%")
    years = ir.yearly_means(s)
    rec["years"] = years
    print("    by year (bps/day): " + "  ".join(f"{y}:{v:+.1f}" for y, v in years.items()))
    if gate:
        ok, why = ir.passes_gate(s)
        rec.update(passes=ok, why=why)
        print(f"    GATE: {'PASS' if ok else 'FAIL'} - {'; '.join(why)}")
    if extra:
        rec.update(extra)
        print("    " + "  ".join(f"{k} {v}" for k, v in extra.items()))
    report[label] = rec


# ---------------------------------------------------------------- 1. benchmarks

def benchmarks(sessions: pd.Index) -> None:
    print("\n== 1. BENCHMARKS (SPY, dividends included, no trading costs)")
    spy = pd.read_parquet(BASE / "daily" / "SPY.parquet").astype("float64")
    spy.index = pd.Index(spy.index.tz_convert(ET).date)
    close = spy.close[~spy.index.duplicated()]
    r = close.pct_change()
    vol20 = r.rolling(20).std().shift(1) * 252 ** 0.5
    w_vol = (0.15 / vol20).clip(upper=1.0)
    above = (close.shift(1) > close.rolling(200).mean().shift(1)).astype(float)
    for label, s in (("SPY held", r),
                     ("SPY, volatility-targeted to 15%/yr", w_vol * r),
                     ("SPY only when above its 200-day average", above * r)):
        show(label, s.reindex(sessions).fillna(0.0), gate=True)


# ---------------------------------------------------------------- 2. stocks-in-play ORB

def breakout(O, H, L, C, level, side, stop_dist, last, mode: str, first: int = 1):
    """
    Stop-order entry at `level` from bar `first` on, stop `stop_dist` away, exit at the close.
    Whether the stop also hit inside the entry bar can't be seen in 5-minute bars:
      worst: it did whenever the bar reached the stop
      best:  never; the stop is checked from the next bar
      path:  the usual reading of a bar - an up bar went open, low, high, close and a down bar open,
             high, low, close - so a long that triggered mid-bar in an up bar is stopped only if the
             close is through the stop, and in a down bar if the low is
    """
    n = len(level)
    rows = np.arange(n)
    J = np.arange(O.shape[1])[None, :]
    window = (J >= first) & (J < last[:, None])
    trig = ((H >= level[:, None]) if side > 0 else (L <= level[:, None])) & window
    has = trig.any(axis=1)
    t = np.where(has, trig.argmax(axis=1), 0)
    ot = O[rows, t]
    entry = np.maximum(ot, level) if side > 0 else np.minimum(ot, level)
    stop = entry - side * stop_dist
    live = (J >= (t + 1)[:, None]) & (J <= last[:, None])
    hit = ((L <= stop[:, None]) if side > 0 else (H >= stop[:, None])) & live
    if mode == "best":
        first_bar = np.zeros(n, dtype=bool)
    else:
        lt, ht, ct = L[rows, t], H[rows, t], C[rows, t]
        through = (lt <= stop) if side > 0 else (ht >= stop)
        if mode == "path":
            gapped = (ot >= level) if side > 0 else (ot <= level)
            with_trend = (ct > ot) if side > 0 else (ct < ot)      # the extreme against us came first
            close_through = (ct <= stop) if side > 0 else (ct >= stop)
            through = np.where(gapped | ~with_trend, through, close_through)
        first_bar = through
    stopped = first_bar | hit.any(axis=1)
    j = np.where(first_bar, t, np.where(hit.any(axis=1), hit.argmax(axis=1), 0))
    oj = O[rows, j]
    gap_fill = np.minimum(oj, stop) if side > 0 else np.maximum(oj, stop)
    exit_px = np.where(stopped, np.where(j == t, stop, gap_fill), C[rows, last])
    gross = side * (exit_px / entry - 1.0)
    return np.where(has, gross, np.nan), stopped & has


def orb_rows(ticker: str, stop_atr: float = 0.10) -> pd.DataFrame:
    days, m = session_matrix(BASE / "m5" / f"{ticker}.parquet")
    d = load_daily(ticker).reindex(days)
    O, H, L, C, V = (m[k] for k in ("open", "high", "low", "close", "volume"))
    first_v = V[:, 0]
    rvol = first_v / pd.Series(first_v).rolling(14, min_periods=10).mean().shift(1).values
    direction = np.sign(C[:, 0] - O[:, 0])
    atr = d.atr.values
    last = last_bar(C)
    ok = ((d.prev_close.values > 5) & (d.vol14.values > 1e6) & (atr > 0.5) & (rvol > 1)
          & (direction != 0) & np.isfinite(rvol) & np.isfinite(atr) & (last > 1))
    out = {"day": days, "ticker": ticker, "rvol": rvol, "side": direction}
    for mode in ("path", "worst", "best"):
        g_long, s_long = breakout(O, H, L, C, H[:, 0], 1, stop_atr * atr, last, mode)
        g_short, s_short = breakout(O, H, L, C, L[:, 0], -1, stop_atr * atr, last, mode)
        out[f"gross_{mode}"] = np.where(direction > 0, g_long, g_short)
        out[f"stopped_{mode}"] = np.where(direction > 0, s_long, s_short)
    return pd.DataFrame(out)[ok]


def orb(sessions: pd.Index) -> None:
    print("\n== 2. STOCKS-IN-PLAY OPENING-RANGE BREAKOUT (top 20 by opening-bar relative volume, "
          "stop 10% of ATR, exit at the close; 5% of the account a stock, so 1x at most)")
    t0 = time.time()
    names = sorted(p.stem for p in (BASE / "m5").glob("*.parquet") if p.stem not in ("SPY", "QQQ"))
    rows = pd.concat([orb_rows(tk) for tk in names], ignore_index=True)
    rows = rows[(rows.day >= START)]
    top = rows.sort_values(["day", "rvol"], ascending=[True, False]).groupby("day").head(20).copy()
    print(f"  {len(names)} stocks, {len(rows):,} eligible stock-days, {len(top):,} picked, {time.time() - t0:.0f}s")

    def account(df: pd.DataFrame, col: str, cost: float) -> pd.Series:
        net = (df[col] - 2 * cost).fillna(0.0)            # picks that never triggered cost nothing
        return (net * 0.05).groupby(df.day).sum().reindex(sessions).fillna(0.0)

    traded = top[top.gross_path.notna()]
    stats = {"picked": len(top), "triggered": f"{len(traded) / len(top):.0%}",
             "stopped": f"{traded.stopped_path.mean():.0%}",
             "avg per trade bps (5 bps/side)": round(float((traded.gross_path - 2 * ir.COST_PER_SIDE).mean()) * 1e4, 1)}
    show("ORB stocks in play, 5 bps a side", account(top, "gross_path", ir.COST_PER_SIDE), extra=stats)
    show("ORB stocks in play, 1 bp a side (cost sensitivity)", account(top, "gross_path", 1e-4), gate=False)
    for mode in ("worst", "best"):
        for cost in (ir.COST_PER_SIDE, 1e-4):
            show(f"ORB bound: {mode} case inside the entry bar, {cost * 1e4:.0f} bp a side",
                 account(top, f"gross_{mode}", cost), gate=False)
    show("ORB longs only, 5 bps a side", account(top[top.side > 0], "gross_path", ir.COST_PER_SIDE), gate=False)
    show("ORB shorts only, 5 bps a side", account(top[top.side < 0], "gross_path", ir.COST_PER_SIDE), gate=False)


# ---------------------------------------------------------------- 3. SPY last half hour

def spy_last_half_hour(sessions: pd.Index) -> None:
    print("\n== 3. SPY LAST-HALF-HOUR MOMENTUM (whole account in SPY 15:30 -> 16:00, long or short)")
    days, m = session_matrix(BASE / "m5" / "SPY.parquet")
    O, C = m["open"], m["close"]
    last = last_bar(C)
    day_close = C[np.arange(len(days)), last]
    prev_close = np.r_[np.nan, day_close[:-1]]
    full = (last == SLOTS - 1) & ~np.isnan(O[:, 72])          # skip early-close days
    first30 = C[:, 5] / prev_close - 1                         # prior close -> 10:00
    to1530 = C[:, 71] / prev_close - 1                         # prior close -> 15:30
    last30 = C[:, SLOTS - 1] / O[:, 72] - 1                    # 15:30 -> 16:00
    idx = pd.Index(days)
    for cost, tag in ((1e-4, "1 bp a side (SPY's real spread)"), (ir.COST_PER_SIDE, "5 bps a side")):
        for label, sig in (("first half hour", first30), ("day so far", to1530)):
            pos = np.where(full & np.isfinite(sig), np.sign(sig), 0.0)
            ret = pos * np.nan_to_num(last30) - 2 * cost * (pos != 0)
            s = pd.Series(ret, index=idx).reindex(sessions).fillna(0.0)
            hit = float((np.sign(last30[pos != 0]) == pos[pos != 0]).mean())
            show(f"SPY momentum on {label}, {tag}", s, gate=True,
                 extra={"right direction": f"{hit:.1%}"})
        if cost == 1e-4:
            s = pd.Series(np.where(full, last30 - 2 * cost, 0.0), index=idx).reindex(sessions).fillna(0.0)
            show("SPY always long the last half hour (reference), 1 bp a side", s, gate=False)


def main() -> None:
    spy_days, _ = session_matrix(BASE / "m5" / "SPY.parquet")
    sessions = pd.Index([d for d in spy_days if d >= START])
    print(f"sessions {sessions[0]} to {sessions[-1]} ({len(sessions)}); gate judged on {ir.HOLDOUT[0]} to {ir.HOLDOUT[1]}")
    print("for reference, the bot's live rules on the same replay: -1.7 bps/day development, -2.8 bps/day holdout")
    benchmarks(sessions)
    spy_last_half_hour(sessions)
    orb(sessions)
    out = BASE / "strategy_lab.json"
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nreport saved: {out}")


if __name__ == "__main__":
    main()
