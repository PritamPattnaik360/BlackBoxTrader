"""
Train and test the news reaction model (backend/app/services/nlp_engine/news_model.py).

Data: Alpaca's headline archive (scripts/fetch_news_history.py) and 5-minute bars
(scripts/fetch_intraday_history.py --extend). Each headline naming 1-3 stocks becomes one
row per stock we have bars for. Labels use only prices after the headline, and are the
stock's return minus SPY's over the same window:
  session_30m   headline 09:30-15:25 ET: next bar's open -> 30 minutes later
  session_close same headlines: next bar's open -> the day's close
  pre_open      headline from the prior close to 09:30: that day's open -> close
                (the gap since the prior close is a feature)

Walk-forward test: for each month, train on all earlier months and test on that month.
Compared with the in-repo rule score alone. Results go in the saved model's info.

    cd backend; python ../scripts/train_news_model.py [--rebuild] [--save] [--target session_30m]
"""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.services.nlp_engine import news_model  # noqa: E402
from fetch_news_history import load as load_news  # noqa: E402

ET = "America/New_York"
M5 = ROOT / "data" / "cache" / "replay" / "m5"
DATASET = ROOT / "data" / "cache" / "news_dataset.parquet"
BAR = pd.Timedelta(minutes=5)
MAX_SYMBOLS = 3
TARGETS = ("session_30m", "session_close", "pre_open")
COST_BPS = 10          # round trip, for the "is it tradeable" line


# ── Dataset ──────────────────────────────────────────────────────────────────

def _bars(ticker: str, since: pd.Timestamp) -> pd.DataFrame | None:
    path = M5 / f"{ticker}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path, columns=["open", "close"])
    df = df[df.index >= since]
    return df if len(df) else None


def _session_index(bars: pd.DataFrame) -> pd.DataFrame:
    """Per ET session date: first bar time, last bar time, open, close."""
    et_day = bars.index.tz_convert(ET).date
    g = bars.groupby(et_day)
    return pd.DataFrame({"first": g.apply(lambda d: d.index[0]), "last": g.apply(lambda d: d.index[-1]),
                         "open": g["open"].first(), "close": g["close"].last()})


def _window(bars: pd.DataFrame, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """Return from the open of the first bar starting in [start, start+10m] to the close of the
    last bar finished by `end` (and after the entry bar). NaN where either is missing."""
    idx = bars.index.values
    o, c = bars["open"].to_numpy(float), bars["close"].to_numpy(float)
    i = np.searchsorted(idx, start, side="left")
    j = np.searchsorted(idx, end - BAR.to_timedelta64(), side="right") - 1
    out = np.full(len(start), np.nan)
    ok = (i < len(idx)) & (j >= 0)
    ok &= np.where(ok, idx[np.minimum(i, len(idx) - 1)] <= start + np.timedelta64(10, "m"), False)
    ok &= j >= i
    out[ok] = c[j[ok]] / o[i[ok]] - 1
    return out


def build_dataset(start: str = "2026-04-28") -> pd.DataFrame:
    news = load_news(start)
    news = news[news["symbols"].str.len() > 0].copy()
    news["syms"] = news["symbols"].str.split(",")
    news["n_symbols"] = news["syms"].str.len()
    news = news[news["n_symbols"] <= MAX_SYMBOLS].explode("syms").rename(columns={"syms": "ticker"})
    have = {p.stem for p in M5.glob("*.parquet")}
    news = news[news["ticker"].isin(have - {"SPY", "QQQ"})]
    print(f"{len(news)} headline-stock rows for {news['ticker'].nunique()} stocks", flush=True)

    since = pd.Timestamp(start, tz="UTC") - pd.Timedelta(days=10)
    spy = _bars("SPY", since)
    spy_days = _session_index(spy)
    session_dates = np.array(spy_days.index)                           # datetime.date, ascending
    session_d64 = session_dates.astype("datetime64[D]")
    session_first = pd.DatetimeIndex(spy_days["first"]).tz_convert("UTC").tz_localize(None).values

    rows = []
    for k, (ticker, g) in enumerate(news.groupby("ticker"), 1):
        bars = _bars(ticker, since)
        if bars is None:
            continue
        days = _session_index(bars)
        t = pd.DatetimeIndex(g["created_at"])
        t_et = t.tz_convert(ET)
        minute = (t_et.hour * 60 + t_et.minute).to_numpy()
        local = np.array(t_et.date).astype("datetime64[D]")
        # the session a headline belongs to: that day's if it came before 16:00, else the next one
        pos = np.where(minute < 960, np.searchsorted(session_d64, local, "left"),
                       np.searchsorted(session_d64, local, "right"))
        valid = pos < len(session_dates)
        sess = np.where(valid, pos, 0)
        same_day = session_d64[sess] == local
        in_session = valid & same_day & (minute >= 570) & (minute < 925)
        pre_open = valid & (~same_day | (minute < 570))

        entry = t.ceil("5min").tz_localize(None).values
        s_first = session_first[sess]
        s_close = (s_first + np.timedelta64(390, "m"))
        r30 = _window(bars, entry, entry + np.timedelta64(30, "m")) - _window(spy, entry, entry + np.timedelta64(30, "m"))
        rcl = _window(bars, entry, s_close) - _window(spy, entry, s_close)
        roc = _window(bars, s_first, s_close) - _window(spy, s_first, s_close)
        prior = (_window(bars, entry - np.timedelta64(30, "m"), entry)
                 - _window(spy, entry - np.timedelta64(30, "m"), entry))

        # yesterday's close-to-close and the gap into this session, each vs SPY
        prev_close = days["close"].shift(1)
        prev2_close = days["close"].shift(2)
        spy_prev, spy_prev2 = spy_days["close"].shift(1), spy_days["close"].shift(2)
        d = session_dates[sess]
        day_ret = (prev_close.reindex(d).to_numpy() / prev2_close.reindex(d).to_numpy() - 1) \
            - (spy_prev.reindex(d).to_numpy() / spy_prev2.reindex(d).to_numpy() - 1)
        gap = (days["open"].reindex(d).to_numpy() / prev_close.reindex(d).to_numpy() - 1) \
            - (spy_days["open"].reindex(d).to_numpy() / spy_prev.reindex(d).to_numpy() - 1)

        base = pd.DataFrame({"id": g["id"].to_numpy(), "ticker": ticker, "created_at": t,
                             "day": pd.to_datetime(d).strftime("%Y-%m-%d"), "headline": g["headline"].to_numpy(),
                             "summary": g["summary"].fillna("").to_numpy(),
                             "n_symbols": g["n_symbols"].to_numpy(), "prior_day_ret": day_ret})
        s = base[in_session].assign(kind="session", minute=minute[in_session] - 570,
                                    prior_ret=prior[in_session], y30=r30[in_session], yclose=rcl[in_session])
        p = base[pre_open].assign(kind="pre_open", minute=0, prior_ret=gap[pre_open],
                                  y30=np.nan, yclose=roc[pre_open])
        rows += [s, p]
        if k % 100 == 0:
            print(f"  {k} stocks", flush=True)
    df = pd.concat(rows, ignore_index=True)
    df = df.dropna(subset=["yclose"]).drop_duplicates(["id", "ticker"])
    DATASET.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(DATASET, compression="zstd")
    return df


# ── Evaluation ───────────────────────────────────────────────────────────────

def target_rows(df: pd.DataFrame, target: str) -> tuple[pd.DataFrame, np.ndarray]:
    if target == "session_30m":
        d = df[(df["kind"] == "session") & df["y30"].notna()]
        return d, d["y30"].to_numpy()
    if target == "session_close":
        d = df[df["kind"] == "session"]
        return d, d["yclose"].to_numpy()
    d = df[df["kind"] == "pre_open"]
    return d, d["yclose"].to_numpy()


def daily_ic(day: np.ndarray, pred: np.ndarray, ret: np.ndarray, min_n: int = 10) -> tuple[float, float, int]:
    """Mean per-day Spearman IC, its t-stat, number of days."""
    ics = []
    for d in np.unique(day):
        m = day == d
        if m.sum() < min_n:
            continue
        a, b = pd.Series(pred[m]).rank(), pd.Series(ret[m]).rank()
        ic = a.corr(b)
        if pd.notna(ic):
            ics.append(ic)
    if len(ics) < 3:
        return float("nan"), float("nan"), len(ics)
    v = np.array(ics)
    return float(v.mean()), float(v.mean() / (v.std(ddof=1) / np.sqrt(len(v)))), len(v)


def spread_bps(day: np.ndarray, pred: np.ndarray, ret: np.ndarray, q: float = 0.2) -> tuple[float, float]:
    """Average per-day (top-quintile mean - bottom-quintile mean) and top-quintile mean, in bps."""
    spreads, tops = [], []
    for d in np.unique(day):
        m = day == d
        if m.sum() < 10:
            continue
        p, r = pred[m], ret[m]
        lo, hi = np.quantile(p, [q, 1 - q])
        if (p >= hi).any() and (p <= lo).any():
            spreads.append(r[p >= hi].mean() - r[p <= lo].mean())
            tops.append(r[p >= hi].mean())
    return float(np.mean(spreads) * 1e4), float(np.mean(tops) * 1e4)


def auc(y: np.ndarray, p: np.ndarray) -> float:
    from sklearn.metrics import roc_auc_score
    return float(roc_auc_score(y, p)) if len(np.unique(y)) == 2 else float("nan")


def make_model(kind: str, C: float):
    if kind == "nn":
        from news_nn import NewsNN
        return NewsNN()
    return news_model.NewsModel(C=C)


def walk_forward(df: pd.DataFrame, target: str, model_kind: str = "lr", C: float = 0.5,
                 min_train_months: int = 2) -> dict:
    d, ret = target_rows(df, target)
    d = d.assign(ret=np.clip(ret, -0.2, 0.2))
    d["month"] = d["day"].str[:7]
    months = sorted(d["month"].unique())
    preds, base, test_rows = [], [], []
    per_month = []
    for m in months[min_train_months:]:
        tr, te = d[d["month"] < m], d[d["month"] == m]
        if len(te) < 200:
            continue
        y = (tr["ret"] > 0).astype(int).to_numpy()
        w = np.clip(np.abs(tr["ret"].to_numpy()) / 0.02, 0.1, 1.5)
        t0 = time.time()
        model = make_model(model_kind, C).fit(tr, y, w)
        p = model.predict(te)
        r = news_model.dense_features(te)["rule_headline"].to_numpy()
        ic, t, n = daily_ic(te["day"].to_numpy(), p, te["ret"].to_numpy())
        bic, bt, _ = daily_ic(te["day"].to_numpy(), r, te["ret"].to_numpy())
        per_month.append({"month": m, "train": len(tr), "test": len(te), "auc": round(auc((te["ret"] > 0), p), 3),
                          "ic": round(ic, 4), "t": round(t, 2), "rule_ic": round(bic, 4), "secs": round(time.time() - t0)})
        print(f"  {target} {model_kind} {m}: {per_month[-1]}", flush=True)
        preds.append(p)
        base.append(r)
        test_rows.append(te)
    if not test_rows:
        return {"target": target, "error": "not enough months"}
    te = pd.concat(test_rows)
    p, r = np.concatenate(preds), np.concatenate(base)
    day, ret = te["day"].to_numpy(), te["ret"].to_numpy()
    ic, t, n = daily_ic(day, p, ret)
    bic, bt, _ = daily_ic(day, r, ret)
    sp, top = spread_bps(day, p, ret)
    bsp, btop = spread_bps(day, r, ret)
    return {"target": target, "model": model_kind, "rows": int(len(te)), "days": n,
            "auc": round(auc(ret > 0, p), 4), "ic": round(ic, 4), "t": round(t, 2),
            "spread_bps": round(sp, 1), "top_bps": round(top, 1),
            "rule_ic": round(bic, 4), "rule_t": round(bt, 2), "rule_spread_bps": round(bsp, 1),
            "months": per_month}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild", action="store_true", help="rebuild the labelled dataset")
    ap.add_argument("--target", choices=TARGETS, action="append")
    ap.add_argument("--model", choices=("lr", "nn"), default="lr")
    ap.add_argument("--C", type=float, default=0.5)
    ap.add_argument("--save", action="store_true", help="fit on everything and save (session_30m model)")
    args = ap.parse_args()

    if args.rebuild or not DATASET.exists():
        t0 = time.time()
        df = build_dataset()
        print(f"dataset: {len(df)} rows in {time.time() - t0:.0f}s", flush=True)
    else:
        df = pd.read_parquet(DATASET)
    print(df.groupby("kind").size().to_dict(), df["day"].min(), "->", df["day"].max(), flush=True)

    results = [walk_forward(df, tgt, args.model, args.C) for tgt in (args.target or TARGETS)]
    for r in results:
        print(json.dumps({k: v for k, v in r.items() if k != "months"}), flush=True)

    if args.save:
        tgt = (args.target or ["session_30m"])[0]
        d, ret = target_rows(df, tgt)
        ret = np.clip(ret, -0.2, 0.2)
        model = make_model(args.model, args.C).fit(d, (ret > 0).astype(int), np.clip(np.abs(ret) / 0.02, 0.1, 1.5))
        model.info = {"target": tgt, "trained_through": df["day"].max(), "rows": int(len(d)),
                      "walk_forward": next(r for r in results if r["target"] == tgt)}
        news_model.save(model)
        print(f"saved {news_model.MODEL_PATH}", flush=True)


if __name__ == "__main__":
    main()
