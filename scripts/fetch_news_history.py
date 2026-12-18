"""
Download Alpaca's news archive (headline, summary, tagged symbols) for training the news model.

Alpaca's archive on this account starts around 2026-04-28. One file per day (gitignored):
data/cache/news/<YYYY-MM-DD>.parquet. Safe to stop and re-run: finished days are skipped
(today is always re-fetched). Throttled so the bot keeps its share of the account's API limit.

    cd backend; python ../scripts/fetch_news_history.py [--start 2026-04-28] [--per-minute 150]
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import settings  # noqa: E402
from fetch_intraday_history import Throttle  # noqa: E402

OUT = ROOT / "data" / "cache" / "news"
COLUMNS = ["id", "created_at", "headline", "summary", "symbols", "source"]


def fetch_day(day: date, throttle: Throttle) -> pd.DataFrame:
    headers = {"APCA-API-KEY-ID": settings.alpaca_api_key, "APCA-API-SECRET-KEY": settings.alpaca_secret_key}
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    rows, token = [], None
    while True:
        q = dict(start=start.isoformat().replace("+00:00", "Z"),
                 end=(start + timedelta(days=1)).isoformat().replace("+00:00", "Z"),
                 limit=50, sort="asc", include_content="false")
        if token:
            q["page_token"] = token
        url = f"{settings.alpaca_data_url}/v1beta1/news?" + urllib.parse.urlencode(q)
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
        for n in page.get("news") or []:
            rows.append({"id": int(n["id"]), "created_at": n["created_at"],
                         "headline": (n.get("headline") or "").strip(),
                         "summary": (n.get("summary") or "").strip(),
                         "symbols": ",".join(n.get("symbols") or []), "source": n.get("source") or ""})
        token = page.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["created_at"] = pd.to_datetime(df["created_at"], utc=True)
    return df.drop_duplicates("id").sort_values("created_at").reset_index(drop=True)


def load(start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """All downloaded headlines (optionally between two ISO dates), oldest first."""
    files = sorted(OUT.glob("*.parquet"))
    if start:
        files = [f for f in files if f.stem >= start]
    if end:
        files = [f for f in files if f.stem <= end]
    if not files:
        return pd.DataFrame(columns=COLUMNS)
    return pd.concat([pd.read_parquet(f) for f in files], ignore_index=True).drop_duplicates("id")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2026-04-28")
    ap.add_argument("--end", default=None, help="last day (default today, UTC)")
    ap.add_argument("--per-minute", type=int, default=150)
    args = ap.parse_args()

    today = datetime.now(timezone.utc).date()
    last = date.fromisoformat(args.end) if args.end else today
    throttle = Throttle(args.per_minute)
    OUT.mkdir(parents=True, exist_ok=True)
    day, total = date.fromisoformat(args.start), 0
    while day <= last:
        path = OUT / f"{day.isoformat()}.parquet"
        if day < today and path.exists():
            day += timedelta(days=1)
            continue
        df = fetch_day(day, throttle)
        tmp = path.with_suffix(".tmp")
        df.to_parquet(tmp, compression="zstd")
        tmp.replace(path)
        total += len(df)
        print(f"{day}: {len(df)} headlines", flush=True)
        day += timedelta(days=1)
    print(f"done, {total} headlines fetched this run", flush=True)


if __name__ == "__main__":
    main()
