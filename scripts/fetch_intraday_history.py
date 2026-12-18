"""
Download daily and regular-session 5-minute bars from Alpaca for the replay test.

Output (gitignored): data/cache/replay/daily/<TICKER>.parquet and data/cache/replay/m5/<TICKER>.parquet.
Safe to stop and re-run: finished tickers are skipped. Throttled so the bot keeps its share
of the account's API limit.

    cd backend; python ../scripts/fetch_intraday_history.py [--extend]
"""
import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import settings  # noqa: E402

OUT = ROOT / "data" / "cache" / "replay"
ALWAYS = ["SPY", "QQQ"]
PAGE = 10_000


class Throttle:
    """Spaces requests evenly across all download threads."""

    def __init__(self, per_minute: int):
        self.gap = 60.0 / per_minute
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.time()
            slot = max(now, self.next)
            self.next = slot + self.gap
        if slot > now:
            time.sleep(slot - now)


def fetch_bars(symbol: str, timeframe: str, start: str, end: str, throttle: Throttle) -> pd.DataFrame:
    headers = {"APCA-API-KEY-ID": settings.alpaca_api_key, "APCA-API-SECRET-KEY": settings.alpaca_secret_key}
    rows, token = [], None
    while True:
        q = dict(timeframe=timeframe, start=start, end=end, limit=PAGE, adjustment="all", feed="sip", sort="asc")
        if token:
            q["page_token"] = token
        url = f"{settings.alpaca_data_url}/v2/stocks/{urllib.parse.quote(symbol)}/bars?" + urllib.parse.urlencode(q)
        for attempt in range(6):
            throttle.wait()
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                    page = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
            except OSError:
                if attempt < 5:
                    time.sleep(5 * (attempt + 1))
                    continue
                raise
        rows += page.get("bars") or []
        token = page.get("next_page_token")
        if not token:
            break
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows).rename(columns=dict(t="time", o="open", h="high", l="low", c="close", v="volume"))
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.set_index("time")[["open", "high", "low", "close", "volume"]].astype("float32")


def regular_session(df: pd.DataFrame) -> pd.DataFrame:
    et = df.index.tz_convert("America/New_York")
    minutes = et.hour * 60 + et.minute
    return df[(minutes >= 570) & (minutes < 960)]


def save(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.to_parquet(tmp, compression="zstd")
    tmp.replace(path)


def symbols() -> list[str]:
    from app.services.universe import universe
    names = {t.replace("-", ".") for t in universe.get_universe()}
    return ALWAYS + sorted(names - set(ALWAYS))


def by_relevance(names: list[str]) -> list[str]:
    """
    5-minute history takes ~60 requests a stock at the account's 200 a minute, so fetch first what the
    replay uses most: days on the bot's scan list plus days liquid and at 4%+ ATR. Lets a partial set be useful.
    """
    from build_replay_panel import WATCHLIST, plan_days
    available = [t for t in names if (OUT / "daily" / f"{t}.parquet").exists()]
    panel, plan = plan_days(available)
    panel = panel[panel["day"].isin(plan)]
    in_band = panel[(panel["atr_pct"] >= 0.04) & (panel["dollar_vol_m"] > 100)].groupby("ticker").size()
    picks = pd.Series([t for p in plan.values() for t in p["swing"] + p["day"]]).value_counts()
    score = in_band.add(picks, fill_value=0).reindex(names).fillna(0)
    score[score.index.isin(ALWAYS + WATCHLIST)] = float("inf")
    return score.sort_values(ascending=False, kind="stable").index.tolist()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--daily-start", default="2020-01-01")
    ap.add_argument("--m5-start", default="2022-01-03")
    ap.add_argument("--per-minute", type=int, default=180)   # the account's limit is 200, shared with the bot
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--extend", action="store_true",
                    help="also top up finished files with the bars since they were downloaded")
    args = ap.parse_args()

    # Alpaca's plan refuses the newest 15 minutes of SIP data
    end = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    throttle = Throttle(args.per_minute)
    names = symbols()
    print(f"{len(names)} symbols, data through {end}", flush=True)

    failed = []

    def fetch_one(kind: str, timeframe: str, start: str, sym: str) -> None:
        path = OUT / kind / f"{sym}.parquet"
        old = None
        if path.exists():
            if not args.extend:
                return
            old = pd.read_parquet(path)
            if old.empty or old.index.max() >= pd.Timestamp(end) - pd.Timedelta(days=1):
                return
        try:
            since = (old.index.max() + pd.Timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ") \
                if old is not None else f"{start}T00:00:00Z"
            df = fetch_bars(sym, timeframe, since, end, throttle)
            if kind == "m5" and not df.empty:
                df = regular_session(df)
            if old is not None:
                if df.empty:
                    return
                df = pd.concat([old, df])
                df = df[~df.index.duplicated(keep="last")].sort_index()
            if df.empty:
                print(f"{kind} {sym}: no data", flush=True)
                return
            save(df, path)
        except Exception as e:
            failed.append((kind, sym, str(e)[:120]))
            print(f"{kind} {sym}: FAILED {e}", flush=True)

    for kind, timeframe, start in (("daily", "1Day", args.daily_start), ("m5", "5Min", args.m5_start)):
        if kind == "m5":
            names = by_relevance(names)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(fetch_one, kind, timeframe, start, sym) for sym in names]
            for i, fut in enumerate(as_completed(futures), 1):
                fut.result()
                if i % 25 == 0:
                    print(f"{kind}: {i}/{len(names)} {time.strftime('%H:%M:%S')}", flush=True)
    print(f"done, {len(failed)} failed: {failed[:20]}", flush=True)


if __name__ == "__main__":
    main()
