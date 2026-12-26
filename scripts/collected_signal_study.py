"""
What the bot's own collected signals are worth, tested on weeks they weren't tuned on.

    python scripts/collected_signal_study.py

Source: data/training/llm_training_sample.jsonl, rows with source="signal_seeder". Each is a
BUY/SELL signal the scanner produced, with the close on the signal's day (entry) and the close on
the next trading day (exit), filled in by tasks/signal_outcome_seeder.py.

Method:
  * one decision per ticker per day: the last signal stamped before 15:45 New York time, so a
    market-on-close order could still have been placed (later signals are dropped)
  * the trading days are split in time: the first 60% pick each rule's threshold, the last 40% test it
  * each rule's daily return is the equal-weight average of its trades that day, minus 10 bp round
    trip; "excess" subtracts the average next-day move of every ticker the scanner signalled that day,
    so a rising market doesn't count as skill
Small sample (about two months, one market regime): read the t-stats, not just the averages.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / "training" / "llm_training_sample.jsonl"
OUT = ROOT / "data" / "cache" / "walk_forward"
COST = 0.0010          # round trip: 5 bp per side
TRAIN_FRAC = 0.6


def load() -> pd.DataFrame:
    rows = []
    with SRC.open() as f:
        for line in f:
            r = json.loads(line)
            if r.get("source") != "signal_seeder":
                continue
            m = json.loads(r["metadata"]) if isinstance(r["metadata"], str) else r["metadata"]
            conf = None
            for part in r["instruction"].split(","):
                if "confidence:" in part:
                    try:
                        conf = float(part.split("confidence:")[1].split()[0])
                    except ValueError:
                        pass
            rows.append({"ts": r["created_at"], "ticker": r["ticker"], "direction": m["direction"],
                         "score": m["composite_score"], "news": m.get("news_score"), "confidence": conf,
                         "entry": m["entry_px"], "exit": m["exit_px"]})
    df = pd.DataFrame(rows)
    ts = pd.to_datetime(df["ts"], format="mixed").dt.tz_localize("UTC").dt.tz_convert("America/New_York")
    df["ts"], df["day"] = ts, ts.dt.normalize().dt.tz_localize(None)
    df = df[(ts.dt.day_of_week < 5) & (ts.dt.hour * 60 + ts.dt.minute < 15 * 60 + 45)]
    df = df.sort_values("ts").groupby(["ticker", "day"]).tail(1)
    df["ret"] = df["exit"] / df["entry"] - 1                  # next-day close-to-close move of the stock
    return df.reset_index(drop=True)


def daily(trades: pd.DataFrame, side: pd.Series) -> pd.Series:
    """Equal-weight daily return of the trades (side = +1 long, -1 short), after costs."""
    t = trades.assign(pnl=side * trades["ret"] - COST)
    return t.groupby("day")["pnl"].mean()


def stats(r: pd.Series, market: pd.Series | None = None) -> dict:
    r = r.dropna()
    if len(r) < 3:
        return {"days": len(r), "mean_bp": np.nan, "t": np.nan, "hit": np.nan, "total": np.nan, "excess_bp": np.nan,
                "excess_t": np.nan}
    t = r.mean() / (r.std(ddof=1) / np.sqrt(len(r))) if r.std() > 0 else np.nan
    out = {"days": len(r), "mean_bp": r.mean() * 1e4, "t": t, "hit": (r > 0).mean(), "total": (1 + r).prod() - 1}
    if market is not None:
        ex = (r - market.reindex(r.index)).dropna()
        out["excess_bp"] = ex.mean() * 1e4
        out["excess_t"] = ex.mean() / (ex.std(ddof=1) / np.sqrt(len(ex))) if len(ex) > 2 and ex.std() > 0 else np.nan
    return out


RULES = {
    # name: (description, fn(df, threshold) -> side series (0 = no trade), threshold grid)
    "follow_signals": ("long BUY, short SELL, as the bot does",
                       lambda d, t: np.where(d["direction"] == "BUY", 1, -1), [None]),
    "fade_signals": ("the opposite of every signal",
                     lambda d, t: np.where(d["direction"] == "BUY", -1, 1), [None]),
    "buy_only": ("long BUY signals with score >= threshold, ignore SELLs",
                 lambda d, t: np.where((d["direction"] == "BUY") & (d["score"] >= t), 1, 0), [0.2, 0.3, 0.4, 0.5]),
    "strong_both": ("long score >= t, short score <= -t",
                    lambda d, t: np.select([d["score"] >= t, d["score"] <= -t], [1, -1], 0), [0.2, 0.3, 0.4]),
    "top_quintile_long": ("each day, long the top fifth of signalled tickers by score",
                          lambda d, t: np.where(d.groupby("day")["score"].rank(pct=True) > 0.8, 1, 0), [None]),
    "bottom_quintile_long": ("each day, long the bottom fifth by score (reversal check)",
                             lambda d, t: np.where(d.groupby("day")["score"].rank(pct=True) <= 0.2, 1, 0), [None]),
    "news_positive_long": ("long when news score >= t",
                           lambda d, t: np.where(d["news"].fillna(-9) >= t, 1, 0), [0.1, 0.3, 0.5]),
}


def main():
    df = load()
    days = np.sort(df["day"].unique())
    split = days[int(len(days) * TRAIN_FRAC)]
    market = df.groupby("day")["ret"].mean()                  # average next-day move of all signalled tickers
    print(f"{len(df):,} signal-days, {df.ticker.nunique()} tickers, {len(days)} trading days "
          f"({pd.Timestamp(days[0]).date()} to {pd.Timestamp(days[-1]).date()}); "
          f"train before {pd.Timestamp(split).date()}, test from it\n")

    rows = []
    for name, (desc, fn, grid) in RULES.items():
        best, best_t = None, -np.inf
        for th in grid:
            side = pd.Series(fn(df, th), index=df.index)
            sel = df[side != 0]
            tr = daily(sel[sel["day"] < split], side[side != 0][sel["day"] < split])
            s = stats(tr)
            score = s["t"] if np.isfinite(s["t"]) else -np.inf
            if score > best_t:
                best, best_t = th, score
        side = pd.Series(fn(df, best), index=df.index)
        sel, sd = df[side != 0], side[side != 0]
        tr = stats(daily(sel[sel["day"] < split], sd[sel["day"] < split]), market)
        te = stats(daily(sel[sel["day"] >= split], sd[sel["day"] >= split]), market)
        rows.append({"rule": name, "description": desc, "threshold": best,
                     "trades_per_day": len(sel) / len(days), **{f"train_{k}": v for k, v in tr.items()},
                     **{f"test_{k}": v for k, v in te.items()}})

    def f(x, nd=1):
        return "-" if x is None or not np.isfinite(x) else f"{x:+.{nd}f}"

    lines = ["### The bot's collected signals, next-day close to close, 10 bp round trip",
             f"{len(df):,} signal-days on {df.ticker.nunique()} tickers, {pd.Timestamp(days[0]).date()} to "
             f"{pd.Timestamp(days[-1]).date()}. Threshold picked on the first {int(TRAIN_FRAC * 100)}% of days "
             f"(train), then tested on the rest. Excess = minus the average move of all signalled tickers that day.",
             "",
             "| Rule | Threshold | Trades/day | Train bp/day (t) | Test bp/day (t) | Test excess bp/day (t) | Test hit rate | Test total |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['rule']} | {r['threshold'] if r['threshold'] is not None else '-'} | {r['trades_per_day']:.1f} | "
                     f"{f(r['train_mean_bp'])} ({f(r['train_t'], 2)}) | {f(r['test_mean_bp'])} ({f(r['test_t'], 2)}) | "
                     f"{f(r['test_excess_bp'])} ({f(r['test_excess_t'], 2)}) | "
                     f"{r['test_hit'] * 100:.0f}% | {f(r['test_total'] * 100)}% |")
    md = "\n".join(lines)
    print(md)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "collected_signals.md").write_text(md + "\n")
    (OUT / "collected_signals.json").write_text(json.dumps(rows, indent=2, default=str))


if __name__ == "__main__":
    sys.exit(main())
