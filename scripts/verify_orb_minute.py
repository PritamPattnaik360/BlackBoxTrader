"""
Re-run the stocks-in-play breakout from strategy_lab.py on 1-minute bars.

The 5-minute replay can't tell whether a tight stop was hit inside the bar the trade entered on, and
the answer swings the result from a clear loss to a clear gain. Here the same picks (same stocks,
days and directions) are traded minute by minute. Inside a single minute the stop is assumed to hit
first whenever that minute reached it (worst case), and the usual bar-path reading is shown alongside.

Downloads one request per trading day (all of that day's picks together) into data/cache/replay/m1/.

    cd backend; python ../scripts/verify_orb_minute.py [--per-minute 60]
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import settings  # noqa: E402
from app.services.backtester import intraday_replay as ir  # noqa: E402
import strategy_lab as lab  # noqa: E402
from fetch_intraday_history import Throttle  # noqa: E402

M1 = lab.BASE / "m1"
PICKS = lab.BASE / "orb_picks.parquet"
MINUTES = 390


def picks() -> pd.DataFrame:
    if PICKS.exists():
        return pd.read_parquet(PICKS)
    names = sorted(p.stem for p in (lab.BASE / "m5").glob("*.parquet") if p.stem not in ("SPY", "QQQ"))
    rows = pd.concat([lab.orb_rows(tk) for tk in names], ignore_index=True)
    rows = rows[rows.day >= lab.START]
    top = rows.sort_values(["day", "rvol"], ascending=[True, False]).groupby("day").head(20)
    atr = {tk: lab.load_daily(tk).atr for tk in top.ticker.unique()}
    top = top.assign(atr=[atr[t].get(d, np.nan) for t, d in zip(top.ticker, top.day)])
    top.to_parquet(PICKS)
    return top


def fetch_day(day, symbols: list[str], throttle: Throttle) -> pd.DataFrame:
    path = M1 / f"{day}.parquet"
    if path.exists():
        return pd.read_parquet(path)
    headers = {"APCA-API-KEY-ID": settings.alpaca_api_key, "APCA-API-SECRET-KEY": settings.alpaca_secret_key}
    start = pd.Timestamp(f"{day} 09:30", tz=lab.ET).tz_convert("UTC").isoformat()
    end = pd.Timestamp(f"{day} 16:00", tz=lab.ET).tz_convert("UTC").isoformat()
    rows, token = [], None
    while True:
        q = dict(symbols=",".join(symbols), timeframe="1Min", start=start, end=end, limit=10_000,
                 adjustment="all", feed="sip", sort="asc")
        if token:
            q["page_token"] = token
        url = f"{settings.alpaca_data_url}/v2/stocks/bars?" + urllib.parse.urlencode(q)
        for attempt in range(6):
            throttle.wait()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                    page = json.load(r)
                break
            except (urllib.error.HTTPError, OSError) as e:
                code = getattr(e, "code", None)
                if attempt < 5 and (code is None or code in (429, 500, 502, 503, 504)):
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
        for sym, bars in (page.get("bars") or {}).items():
            rows += [dict(ticker=sym, t=b["t"], open=b["o"], high=b["h"], low=b["l"], close=b["c"]) for b in bars]
        token = page.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=["ticker", "t", "open", "high", "low", "close"])
    df.to_parquet(path)
    return df


def minute_matrix(df: pd.DataFrame, tickers: list[str]) -> dict[str, np.ndarray]:
    """(len(tickers) x 390) arrays, minute 0 = 09:30 ET, NaN where a minute had no trades."""
    t = pd.to_datetime(df.t, utc=True).dt.tz_convert(lab.ET)
    slot = ((t.dt.hour * 60 + t.dt.minute) - 570).values
    pos = {tk: i for i, tk in enumerate(tickers)}
    row = df.ticker.map(pos).values
    ok = (slot >= 0) & (slot < MINUTES) & ~pd.isna(row)
    out = {}
    for col in ("open", "high", "low", "close"):
        m = np.full((len(tickers), MINUTES), np.nan)
        m[row[ok].astype(int), slot[ok]] = df[col].values[ok]
        out[col] = m
    return out


def simulate(day_picks: pd.DataFrame, bars: pd.DataFrame) -> pd.DataFrame:
    tickers = list(day_picks.ticker)
    m = minute_matrix(bars, tickers)
    O, H, L, C = m["open"], m["high"], m["low"], m["close"]
    # Opening range = the first 5-minute bar, rebuilt from its minutes. NaN minutes are skipped.
    with np.errstate(all="ignore"):
        or_high, or_low = np.nanmax(H[:, :5], axis=1), np.nanmin(L[:, :5], axis=1)
    last = lab.last_bar(C)
    side = day_picks.side.values
    stop_dist = 0.10 * day_picks.atr.values
    out = {"day": day_picks.day.values, "ticker": tickers, "side": side,
           "gross_m5_path": day_picks.gross_path.values, "gross_m5_worst": day_picks.gross_worst.values}
    for mode in ("worst", "path"):
        g_long, _ = lab.breakout(O, H, L, C, or_high, 1, stop_dist, last, mode, first=5)
        g_short, _ = lab.breakout(O, H, L, C, or_low, -1, stop_dist, last, mode, first=5)
        out[f"gross_m1_{mode}"] = np.where(side > 0, g_long, g_short)
    return pd.DataFrame(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-minute", type=int, default=60)
    args = ap.parse_args()
    M1.mkdir(parents=True, exist_ok=True)
    top = picks()
    days = sorted(top.day.unique())
    print(f"{len(top):,} picks on {len(days)} days", flush=True)
    throttle = Throttle(args.per_minute)
    trades, t0 = [], time.time()
    for i, (day, g) in enumerate(top.groupby("day", sort=True)):
        trades.append(simulate(g, fetch_day(day, sorted(g.ticker), throttle)))
        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{len(days)} days, {time.time() - t0:.0f}s", flush=True)
    tr = pd.concat(trades, ignore_index=True)
    tr.to_parquet(lab.BASE / "orb_minute_trades.parquet")

    both = tr.dropna(subset=["gross_m5_path", "gross_m1_worst"])
    print(f"\n{len(tr):,} picks; {tr.gross_m1_worst.notna().sum():,} triggered on 1-minute bars, "
          f"{tr.gross_m5_path.notna().sum():,} on 5-minute bars")
    for col in ("gross_m5_worst", "gross_m5_path", "gross_m1_worst", "gross_m1_path"):
        print(f"  {col:16s} avg gross per trade {both[col].mean() * 1e4:+6.1f} bps   "
              f"winners {(both[col] > 0).mean():.0%}")
    print(f"  per-trade correlation, 5-minute path vs 1-minute worst: {both.gross_m5_path.corr(both.gross_m1_worst):.2f}")

    sessions = pd.Index([d for d in lab.session_matrix(lab.BASE / "m5" / "SPY.parquet")[0] if d >= lab.START])

    def account(col: str, cost: float) -> pd.Series:
        net = (tr[col] - 2 * cost).where(tr[col].notna(), 0.0)
        return (net * 0.05).groupby(tr.day).sum().reindex(sessions).fillna(0.0)

    print("\n== ORB stocks in play on 1-minute bars (5% of the account a stock)")
    lab.show("1-minute, stop first inside a minute, 5 bps a side", account("gross_m1_worst", ir.COST_PER_SIDE))
    lab.show("1-minute, bar-path reading, 5 bps a side", account("gross_m1_path", ir.COST_PER_SIDE), gate=False)
    lab.show("1-minute, stop first inside a minute, 2 bps a side", account("gross_m1_worst", 2e-4), gate=False)
    lab.show("1-minute, stop first inside a minute, 10 bps a side", account("gross_m1_worst", 1e-3), gate=False)
    out = lab.BASE / "orb_minute_report.json"
    out.write_text(json.dumps(lab.report, indent=2, default=str))
    print(f"\nreport saved: {out}")


if __name__ == "__main__":
    main()
