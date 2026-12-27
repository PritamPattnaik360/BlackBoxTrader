"""
Economy-wide news and macro series, aligned to trading days by the date they were KNOWN.

  news    San Francisco Fed Daily News Sentiment Index (newspaper articles about the economy, 1980 on)
  epu     US daily Economic Policy Uncertainty index (FRED USEPUINDXD)
  claims  initial jobless claims, 4-week average (FRED ICSA)
  credit  Baa corporate yield minus the 10-year Treasury (FRED BAA10Y)

Downloads need no key and are cached for a day in data/cache/macro/ (gitignored).
"""
from __future__ import annotations

import io
import re
import time
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd

CACHE = Path(__file__).resolve().parents[4] / "data" / "cache" / "macro"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={}"
NEWS_URL = "https://www.frbsf.org/wp-content/uploads/news_sentiment_data.xlsx"
FRED_IDS = {"epu": "USEPUINDXD", "claims": "ICSA", "credit": "BAA10Y"}
SERIES = ("news", *FRED_IDS)
# Calendar days from an observation's date until it can be used. Claims are dated by the Saturday that
# ends the week and come out the next Thursday; the news index is updated about once a week.
KNOWN_AFTER_DAYS = {"news": 7, "epu": 2, "claims": 6, "credit": 2}
MAX_AGE_S = 24 * 3600

_ROW = re.compile(r'<c r="A\d+"[^>]*><v>([\d.]+)</v></c><c r="B\d+"[^>]*><v>([-\d.Ee+]+)</v></c>')


def _download(name: str, url: str, max_age: float) -> bytes:
    path = CACHE / name
    if path.exists() and time.time() - path.stat().st_mtime < max_age:
        return path.read_bytes()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60) as r:
            body = r.read()
    except OSError:
        if path.exists():       # an old copy beats none: staleness is visible in the series' last date
            return path.read_bytes()
        raise
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return body


def parse_news_xlsx(body: bytes) -> pd.Series:
    """The index's (date, value) rows, read from the workbook's XML so no Excel package is needed."""
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        best: list = []
        for name in z.namelist():
            if name.startswith("xl/worksheets/sheet"):
                rows = _ROW.findall(z.read(name).decode("utf-8", "replace"))
                best = max(best, rows, key=len)
    if not best:
        raise ValueError("no (date, value) rows in the news sentiment workbook")
    dates = pd.Timestamp("1899-12-30") + pd.to_timedelta([float(d) for d, _ in best], unit="D")
    return pd.Series([float(v) for _, v in best], index=pd.DatetimeIndex(dates)).sort_index()


def parse_fred_csv(body: bytes) -> pd.Series:
    df = pd.read_csv(io.BytesIO(body), na_values=["."])
    return pd.Series(df.iloc[:, 1].astype(float).values, index=pd.to_datetime(df.iloc[:, 0])).dropna().sort_index()


def raw_series(max_age: float = MAX_AGE_S) -> dict[str, pd.Series]:
    """Each series by observation date (claims as a 4-week average)."""
    out = {"news": parse_news_xlsx(_download("news_sentiment.xlsx", NEWS_URL, max_age))}
    for name, fred_id in FRED_IDS.items():
        out[name] = parse_fred_csv(_download(f"{fred_id}.csv", FRED_URL.format(fred_id), max_age))
    out["claims"] = out["claims"].rolling(4).mean().dropna()
    return out


def as_known(raw: dict[str, pd.Series], days: pd.DatetimeIndex) -> pd.DataFrame:
    """The latest value of each series that was already public on each day in `days`."""
    out = {}
    for name, s in raw.items():
        known = s.copy()
        known.index = known.index + pd.Timedelta(days=KNOWN_AFTER_DAYS[name])
        out[name] = known.reindex(known.index.union(days)).ffill().reindex(days)
    return pd.DataFrame(out, index=days)
