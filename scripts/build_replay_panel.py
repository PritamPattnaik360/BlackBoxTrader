"""
Turn downloaded bars into the panels scripts/replay_eval.py reads.

Every row uses only what the bot could have known at that moment: daily data through the prior
close, 5-minute bars that have already finished. Scores come from the bot's own code (intraday,
momentum, mean_reversion, technical, trendlines, the bias vote and the stock screen), so the replay
can't drift from what runs live. News is the one input that can't be rebuilt, so it is 0 here.

  xs/     every liquid stock at 10:00 ET, for the cross-sectional volatility tests
  scans/  the bot's daily scan list, every 15 minutes from 10:00 to 15:30 ET, for rule replays

    cd backend; python ../scripts/build_replay_panel.py
"""
import argparse
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.services.backtester import intraday_replay as ir  # noqa: E402
from app.services.quant_engine import intraday, mean_reversion, momentum, technical, trendlines  # noqa: E402

BASE = ROOT / "data" / "cache" / "replay"
PANEL = BASE / "panel"
ET = "America/New_York"
WATCHLIST = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "JPM", "SPY", "QQQ"]
SCAN_MINUTES = list(range(600, 931, 15))     # 10:00 .. 15:30 ET, the day-trade window
LOOKBACK_2Y = 504
XS_MINUTE = 600
FLATTEN_MINUTE = 950
STOP_ATR = 0.6


def load_daily(ticker: str) -> pd.DataFrame:
    df = pd.read_parquet(BASE / "daily" / f"{ticker}.parquet").astype("float64")
    df.index = pd.Index(df.index.tz_convert(ET).date, name="day")
    return df[~df.index.duplicated()]


def load_vix() -> pd.Series:
    path = BASE / "vix.parquet"
    if path.exists():
        return pd.read_parquet(path)["close"]
    import yfinance as yf
    raw = yf.download("^VIX", start="2020-01-01", progress=False, auto_adjust=True)
    close = raw["Close"].squeeze().dropna()
    close.index = pd.Index(pd.to_datetime(close.index).date, name="day")
    close.astype("float64").to_frame("close").to_parquet(path)
    return close


def plan_days(names: list[str]) -> tuple[pd.DataFrame, dict]:
    """Per-session screen and bias, built only from data through the prior close."""
    from app.services.strategy.market_bias import bias_from_series
    from app.services.universe.universe import pick_candidates

    spy = load_daily("SPY")["close"]
    vix = load_vix()
    spy_ret = spy / spy.shift(63) - 1
    frames = {}
    for t in names:
        try:
            m = ir.daily_metrics(load_daily(t), spy_ret)
        except Exception as e:
            print(f"metrics {t}: {e}", flush=True)
            continue
        # Shift to the next session on this ticker's own calendar: nothing from the session itself leaks in
        idx = load_daily(t).index
        nxt = pd.Series(idx[1:], index=idx[:-1])
        m = m[m.index.isin(nxt.index)]
        m.index = pd.Index(nxt.loc[m.index].values, name="day")
        frames[t] = m
    panel = pd.concat(frames, names=["ticker", "day"]).reset_index()

    m5_days = pd.read_parquet(BASE / "m5" / "SPY.parquet", columns=["open"]).index.tz_convert(ET).date
    sessions = sorted(set(m5_days))
    plan = {}
    by_day = {d: g.set_index("ticker") for d, g in panel.groupby("day")}
    closes = spy.sort_index()
    for d in sessions:
        cross = by_day.get(d)
        if cross is None or len(cross) < 30:
            continue
        s = closes[closes.index < d].tail(251)
        v = vix[vix.index < d]
        if len(s) < 60:
            continue
        ctx = bias_from_series(s, v)
        swing, day = pick_candidates(cross, ctx["bias"])
        plan[d] = dict(bias=ctx["bias"], bias_score=ctx["score"], vix=ctx["vix"], swing=swing, day=day,
                       spy_5d=float(s.iloc[-1] / s.iloc[-6] - 1), spy_vs_20dma=float(s.iloc[-1] / s.tail(20).mean() - 1),
                       spy_prev_close=float(s.iloc[-1]))
    return panel, plan


def process_ticker(ticker: str, metrics: pd.DataFrame, cand_bias: dict, plan_bias: dict) -> tuple[str, int, int]:
    daily = load_daily(ticker)
    m5 = pd.read_parquet(BASE / "m5" / f"{ticker}.parquet").astype("float64")
    et = m5.index.tz_convert(ET)
    days = np.array(et.date)
    mins = np.asarray(et.hour * 60 + et.minute)
    o, h, l, c, v = (m5[k].values for k in ("open", "high", "low", "close", "volume"))
    met = metrics.set_index("day")
    xs_rows, scan_rows = [], []
    boundaries = np.flatnonzero(np.r_[True, days[1:] != days[:-1], True])
    past_vols: list[np.ndarray] = []      # earlier sessions' 5-minute volumes, for time-of-day RVOL

    for b0, b1 in zip(boundaries[:-1], boundaries[1:]):
        d = days[b0]
        prior_vols = past_vols[-intraday.RVOL_SESSIONS_DEFAULT:]
        past_vols.append(v[b0:b1])
        if d not in met.index or d not in plan_bias:
            continue
        minute = mins[b0:b1]
        i10 = int(np.searchsorted(minute, XS_MINUTE))
        flat = int(np.searchsorted(minute, FLATTEN_MINUTE))
        if flat >= len(minute):
            flat = len(minute) - 1        # half-days close early
        if i10 >= flat:
            continue
        hist = daily[daily.index < d].tail(LOOKBACK_2Y)
        if len(hist) < 70:
            continue
        row = met.loc[d]
        price_prev = float(hist["close"].iloc[-1])
        atr = float(row["atr_pct"]) * price_prev
        oo, hh, ll = o[b0:b1], h[b0:b1], l[b0:b1]
        closes = hist["close"]
        mom = momentum.compute(closes)

        if row["dollar_vol_m"] > 100:
            flat_long = ir.simulate_trade(oo, hh, ll, i10, flat, "long", cost_per_side=0.0)
            stop_long = ir.simulate_trade(oo, hh, ll, i10, flat, "long", STOP_ATR * atr, cost_per_side=0.0)
            stop_short = ir.simulate_trade(oo, hh, ll, i10, flat, "short", STOP_ATR * atr, cost_per_side=0.0)
            if flat_long is not None:
                xs_rows.append(dict(ticker=ticker, day=d, atr_pct=float(row["atr_pct"]), dollar_vol_m=float(row["dollar_vol_m"]),
                                    momentum=mom, gross_long=flat_long.gross, stop_long=stop_long.gross, stop_short=stop_short.gross,
                                    from_open=float(oo[i10] / oo[0] - 1), candidate=d in cand_bias))

        if d in cand_bias:
            bias = plan_bias[d]
            mr = mean_reversion.compute(closes)
            tech = technical.compute(closes)
            tl = trendlines.compute(hist, 5, 90)["score"]
            avg_vol = float(hist["volume"].mean())
            session = pd.DataFrame({"open": oo, "high": hh, "low": ll, "close": c[b0:b1], "volume": v[b0:b1]})
            for t in SCAN_MINUTES:
                k = int(np.searchsorted(minute, t))       # bars before t have finished; the bar at t is the entry
                if k >= flat or k < 3:
                    continue
                rvol = intraday.rvol_by_time_of_day(v[b0:b0 + k], prior_vols)
                res = intraday.compute_all(session.iloc[:k], avg_vol, bias, rvol=rvol)
                scan_rows.append(dict(ticker=ticker, day=d, minute=t, entry_bar=k, flat_bar=flat, bias=bias, atr=atr, pick=cand_bias[d],
                                      intraday=res["combined"], vwap=res["vwap"], orb=res["orb"], imom=res["intraday_momentum"],
                                      fade=res["fade"], rvol=res["rvol"], momentum=mom, mean_reversion=mr, technical=tech, trendlines=tl))
    for name, rows in (("xs", xs_rows), ("scans", scan_rows)):
        out = PANEL / name / f"{ticker}.parquet"
        out.parent.mkdir(parents=True, exist_ok=True)
        if rows:
            pd.DataFrame(rows).to_parquet(out, compression="zstd")
        elif out.exists():
            out.unlink()
    return ticker, len(xs_rows), len(scan_rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    t0 = time.time()
    # Screen the whole universe each day, as the bot does, even if only some 5-minute bars are downloaded so far
    all_names = sorted(p.stem for p in (BASE / "daily").glob("*.parquet"))
    names = sorted({p.stem for p in (BASE / "m5").glob("*.parquet")} & set(all_names))
    print(f"{len(all_names)} tickers screened, {len(names)} have 5-minute bars", flush=True)
    panel, plan = plan_days(all_names)
    PANEL.mkdir(parents=True, exist_ok=True)
    with open(PANEL / "plan.pkl", "wb") as f:
        pickle.dump(plan, f)
    print(f"{len(plan)} sessions, bias days: {pd.Series([p['bias'] for p in plan.values()]).value_counts().to_dict()}", flush=True)

    cand: dict[str, dict] = {}
    for d, p in plan.items():
        for t, kind in [(t, "watch") for t in WATCHLIST] + [(t, "swing") for t in p["swing"]] + [(t, "day") for t in p["day"]]:
            cand.setdefault(t, {})[d] = kind
    plan_bias = {d: p["bias"] for d, p in plan.items()}
    by_ticker = {t: g for t, g in panel.groupby("ticker")}

    done = xs = scans = 0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(process_ticker, t, by_ticker[t], cand.get(t, {}), plan_bias) for t in names if t in by_ticker]
        for fut in as_completed(futs):
            try:
                _, a, b = fut.result()
                xs += a
                scans += b
            except Exception as e:
                print(f"worker failed: {e}", flush=True)
            done += 1
            if done % 50 == 0:
                print(f"{done}/{len(futs)} tickers, {xs:,} cross-section rows, {scans:,} scan rows, {time.time()-t0:.0f}s", flush=True)
    print(f"done: {xs:,} cross-section rows, {scans:,} scan rows in {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
