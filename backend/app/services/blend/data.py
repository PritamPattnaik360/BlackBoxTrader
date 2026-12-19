"""
Market data for the blend, from Alpaca's REST APIs, cached under data/cache/blend/.

- Minute bars (raw, SIP) for SPY and QQQ: one parquet per symbol, extended forward or backward as needed.
- Daily bars for SPY / QQQ (all-adjusted closes for volatility, raw closes as the official close): fetched fresh.
- Daily bars for every listed US common stock (momentum): written in resumable parts, then laid out as
  day x symbol matrices.
- The exchange calendar (session open/close, half days).

The free data plan refuses SIP bars from the last 15 minutes, so history always ends at least 16 minutes
ago, and today's bars for live decisions come from the feed in settings.blend_live_feed (IEX by default).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.config import settings
from app.services.blend import core

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parents[4]
CACHE = ROOT / "data" / "cache" / "blend"
DATA_URL = "https://data.alpaca.markets"
PAGE = 10_000
SYMBOLS_PER_REQUEST = 100


class Throttle:
    """Spaces requests evenly across threads so the bot keeps its share of the account's API limit."""

    def __init__(self, per_minute: int):
        self.gap = 60.0 / per_minute
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.time()
            slot = max(now, self.next)
            self.next = slot + self.gap
        if slot > now:
            time.sleep(slot - now)


_throttle = Throttle(120)


def set_rate(per_minute: int) -> None:
    global _throttle
    _throttle = Throttle(per_minute)


def _keys() -> tuple[str, str]:
    """Data API keys: the main account's, else the blend account's (both see the same market data)."""
    if settings.alpaca_api_key:
        return settings.alpaca_api_key, settings.alpaca_secret_key
    key = getattr(settings, "blend_alpaca_api_key", "")
    if key:
        return key, settings.blend_alpaca_secret_key
    raise RuntimeError("No Alpaca keys configured for market data")


def _trading_url() -> str:
    paper = settings.trading_mode == "paper"
    return "https://paper-api.alpaca.markets" if paper else "https://api.alpaca.markets"


def get_json(url: str, params: dict | None = None) -> dict | list:
    """GET with the account keys, throttled, retrying rate limits and server errors."""
    key, secret = _keys()
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    for attempt in range(6):
        _throttle.wait()
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 5:
                time.sleep(5 * (attempt + 1))
                continue
            body = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"Alpaca {e.code} for {url.split('?')[0]}: {body}") from e
        except OSError:
            if attempt < 5:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def _sip_end(end: datetime) -> datetime:
    """SIP history must be at least 15 minutes old on the free plan."""
    return min(end, datetime.now(timezone.utc) - timedelta(minutes=16))


def _iso(moment: datetime | date) -> str:
    if isinstance(moment, datetime):
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return moment.isoformat()


def bars(symbols: list[str], timeframe: str, start: datetime | date, end: datetime | date,
         adjustment: str = "raw", feed: str = "sip") -> pd.DataFrame:
    """Bars for several symbols: columns symbol, time (UTC), open, high, low, close, volume."""
    params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": _iso(start), "end": _iso(end),
              "limit": PAGE, "adjustment": adjustment, "feed": feed, "sort": "asc"}
    columns: dict[str, list] = {c: [] for c in ("symbol", "time", "open", "high", "low", "close", "volume")}
    token = None
    while True:
        page = get_json(f"{DATA_URL}/v2/stocks/bars", {**params, **({"page_token": token} if token else {})})
        for symbol, rows in (page.get("bars") or {}).items():
            columns["symbol"] += [symbol] * len(rows)
            columns["time"] += [r["t"] for r in rows]
            columns["open"] += [r["o"] for r in rows]
            columns["high"] += [r["h"] for r in rows]
            columns["low"] += [r["l"] for r in rows]
            columns["close"] += [r["c"] for r in rows]
            columns["volume"] += [r["v"] for r in rows]
        token = page.get("next_page_token")
        if not token:
            break
    frame = pd.DataFrame(columns)
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = frame[column].astype(float)
    return frame


def daily_closes(symbol: str, start: date, end: date, adjustment: str) -> pd.Series:
    """Daily closes by New York date."""
    frame = bars([symbol], "1Day", start, _sip_end(datetime.combine(end, datetime.max.time(), ET)), adjustment)
    if frame.empty:
        raise ValueError(f"No daily bars for {symbol}")
    days = frame["time"].dt.tz_convert(ET).dt.date
    series = pd.Series(frame["close"].to_numpy(), index=days.to_numpy())
    if series.index.duplicated().any():
        raise ValueError(f"Duplicate daily bars for {symbol}")
    return series.sort_index()


# --------------------------------------------------------------------------------------------------
# Calendar
# --------------------------------------------------------------------------------------------------


def sessions(start: date, end: date) -> pd.DataFrame:
    """Exchange sessions in [start, end]: index date; columns open, close (New York time), minutes."""
    rows = get_json(f"{_trading_url()}/v2/calendar", {"start": start.isoformat(), "end": end.isoformat()})
    records = []
    for row in rows:
        day = date.fromisoformat(row["date"])
        opens = datetime.combine(day, datetime.strptime(row["open"], "%H:%M").time(), ET)
        closes = datetime.combine(day, datetime.strptime(row["close"], "%H:%M").time(), ET)
        records.append({"date": day, "open": opens, "close": closes,
                        "minutes": int((closes - opens).total_seconds() // 60)})
    return pd.DataFrame(records).set_index("date")


# --------------------------------------------------------------------------------------------------
# Minute bars and grids (noise sleeve)
# --------------------------------------------------------------------------------------------------


def _minute_path(symbol: str) -> Path:
    return CACHE / f"minute_{symbol.lower()}.parquet"


def _save(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    frame.to_parquet(tmp)
    tmp.replace(path)


def minute_history(symbol: str, start: date, end: date) -> pd.DataFrame:
    """Raw SIP minute bars (UTC index) for New York dates [start, end], cached and extended as needed."""
    path = _minute_path(symbol)
    want_start = datetime.combine(start, datetime.min.time(), ET)
    want_end = _sip_end(datetime.combine(end + timedelta(days=1), datetime.min.time(), ET))
    cached = pd.read_parquet(path) if path.exists() else pd.DataFrame()
    parts = [cached] if not cached.empty else []
    if cached.empty:
        parts.append(bars([symbol], "1Min", want_start, want_end).set_index("time").drop(columns="symbol"))
    else:
        if want_start < cached.index[0]:
            before = bars([symbol], "1Min", want_start, cached.index[0] - timedelta(minutes=1))
            parts.insert(0, before.set_index("time").drop(columns="symbol"))
        if want_end > cached.index[-1] + timedelta(minutes=1):
            after = bars([symbol], "1Min", cached.index[-1] + timedelta(minutes=1), want_end)
            parts.append(after.set_index("time").drop(columns="symbol"))
    frame = pd.concat([p for p in parts if not p.empty]).sort_index()
    frame = frame[~frame.index.duplicated(keep="last")]
    if len(parts) > 1 or cached.empty:
        _save(frame, path)
    return frame[(frame.index >= want_start) & (frame.index < want_end)]


def today_minutes(symbol: str, session_open: datetime, now: datetime, feed: str) -> pd.DataFrame:
    """Today's minute bars from the open until now (UTC index), from the live feed."""
    frame = bars([symbol], "1Min", session_open, now, feed=feed)
    return frame.set_index("time").drop(columns="symbol")


def build_grid(symbol: str, minutes: pd.DataFrame, calendar: pd.DataFrame, adjusted: pd.Series,
               official: pd.Series, open_last_day: bool = False) -> core.MinuteGrid:
    """Lay minute bars inside each session on a day x minute grid (notebook `build_grid`).

    Sessions without minute bars are dropped. Daily closes must exist for every day except, when
    `open_last_day`, the final (still trading) one.
    """
    bar_days = pd.Index(minutes.index.tz_convert(ET).date)
    present = set(bar_days.unique())
    days = [day for day in calendar.index if day in present]
    session_minutes = calendar.loc[days, "minutes"].to_numpy()
    open_times = pd.DatetimeIndex([calendar.at[day, "open"] for day in days]).tz_convert("UTC")
    day_index = pd.Index(days).get_indexer(bar_days)
    keep = day_index >= 0
    frame, day_index = minutes[keep], day_index[keep]
    elapsed = (frame.index - open_times[day_index]) / pd.Timedelta(minutes=1)
    minute = np.floor(np.asarray(elapsed, dtype=float)).astype(int)
    inside = (minute >= 0) & (minute < session_minutes[day_index])
    arrays = {}
    for column in ("open", "high", "low", "close", "volume"):
        values = np.full((len(days), 390), np.nan)
        values[day_index[inside], minute[inside]] = frame[column].to_numpy()[inside]
        arrays[column] = values
    adjusted_close = np.array([adjusted.get(day, np.nan) for day in days], dtype=float)
    official_close = np.array([official.get(day, np.nan) for day in days], dtype=float)
    check = slice(0, len(days) - 1) if open_last_day else slice(None)
    for name, values in (("adjusted close", adjusted_close), ("official close", official_close)):
        missing = [days[i] for i in np.flatnonzero(~np.isfinite(values[check]))]
        if missing:
            raise ValueError(f"{symbol}: {name} missing for {len(missing)} sessions, first {missing[:3]}")
    return core.MinuteGrid(symbol, days, session_minutes, adjusted_close=adjusted_close,
                           official_close=official_close, **arrays)


# --------------------------------------------------------------------------------------------------
# Stocks (momentum)
# --------------------------------------------------------------------------------------------------

_FUND = re.compile(r"\b(ETF|ETN|ETP|Fund|Funds|iShares|ProShares|Direxion|SPDR|Invesco|Vanguard|VanEck|WisdomTree|"
                   r"GraniteShares|Leveraged|Inverse|Index|Portfolio|Warrants?|Units?|Rights?|Preferred|Notes?|"
                   r"Debentures?|Depositary Shares? (?:each )?representing)\b", re.IGNORECASE)
_TRUST = re.compile(r"\bTrust\b", re.IGNORECASE)
_OPERATING_TRUST = re.compile(r"Realty|Real Estate|Propert|Residential|Bank|Bancorp|Financial|Northern Trust|"
                              r"Wilmington|Hospitality|Healthcare|Housing|Office|Industrial|Storage|Capital",
                              re.IGNORECASE)
_SYMBOL = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
_EXCHANGES = {"NYSE", "NASDAQ", "AMEX"}


def is_common_stock(asset: dict) -> bool:
    """Approximates the notebook's common-stock list from Alpaca's asset fields (no ETFs, funds, warrants...)."""
    name = asset.get("name") or ""
    if asset.get("exchange") not in _EXCHANGES or not _SYMBOL.match(asset.get("symbol", "")):
        return False
    if _FUND.search(name):
        return False
    if _TRUST.search(name) and not _OPERATING_TRUST.search(name):
        return False
    return bool(asset.get("tradable"))


def common_stock_symbols() -> list[str]:
    """Active, tradable US common stocks on NYSE / Nasdaq / NYSE American (cached for the day)."""
    path = CACHE / "common_stocks.json"
    today = datetime.now(ET).date().isoformat()
    if path.exists():
        saved = json.loads(path.read_text())
        if saved.get("date") == today:
            return saved["symbols"]
    assets = get_json(f"{_trading_url()}/v2/assets", {"status": "active", "asset_class": "us_equity"})
    symbols = sorted(a["symbol"] for a in assets if is_common_stock(a))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"date": today, "symbols": symbols}))
    logger.info(f"[BLEND] {len(symbols):,} common stocks of {len(assets):,} active assets")
    return symbols


def _stock_dir(name: str) -> Path:
    return CACHE / f"stocks_{name}"


def stock_meta(name: str) -> dict | None:
    """The cached panel's range and status, or None."""
    path = _stock_dir(name) / "meta.json"
    return json.loads(path.read_text()) if path.exists() else None


def _fetch_parts(directory: Path, symbols: list[str], start: date, end: date, tag: str) -> None:
    """Fetch all-adjusted and raw daily bars in symbol chunks; each finished chunk is a part file (resumable)."""
    end_time = _sip_end(datetime.combine(end + timedelta(days=1), datetime.min.time(), ET))
    chunks = [symbols[i:i + SYMBOLS_PER_REQUEST] for i in range(0, len(symbols), SYMBOLS_PER_REQUEST)]
    for k, chunk in enumerate(chunks):
        path = directory / f"{tag}_{k:04d}.parquet"
        if path.exists():
            continue
        frames = []
        for adjustment in ("all", "raw"):
            frame = bars(chunk, "1Day", start, end_time, adjustment)
            frame["date"] = frame["time"].dt.tz_convert(ET).dt.date
            frames.append(frame[["symbol", "date", "close", "volume"]].rename(
                columns={"close": f"close_{adjustment}", "volume": f"volume_{adjustment}"}))
        merged = frames[0].merge(frames[1], on=["symbol", "date"], how="inner")  # notebook: inner join
        _save(merged[["symbol", "date", "close_all", "close_raw", "volume_raw"]], path)
        if (k + 1) % 10 == 0 or k + 1 == len(chunks):
            logger.info(f"[BLEND] stock bars {tag}: {k + 1}/{len(chunks)} chunks")


def refresh_stocks(name: str, start: date, end: date, mode: str = "full") -> None:
    """Update the cached stock panel `name`.

    full: refetch [start, end] (all-adjusted prices change after every dividend and split, so a full
          refetch keeps the history consistent); an interrupted full fetch resumes where it stopped.
    append: add the sessions after the cached end through `end` (used for the one day between the
          morning refresh and the month-end decision).
    """
    directory = _stock_dir(name)
    meta_path = directory / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    if mode == "full":
        target = {"start": start.isoformat(), "end": end.isoformat()}
        if {k: meta.get(k) for k in target} != target:
            shutil.rmtree(directory, ignore_errors=True)
            directory.mkdir(parents=True, exist_ok=True)
            meta = {**target, "complete": False, "symbols": common_stock_symbols(), "appended": []}
            meta_path.write_text(json.dumps(meta))
        if not meta.get("complete"):
            _fetch_parts(directory, meta["symbols"], start, end, "base")
            meta["complete"] = True
            meta_path.write_text(json.dumps(meta))
        return
    if not meta.get("complete"):
        raise RuntimeError(f"Stock panel {name} has no complete base fetch to append to")
    last = date.fromisoformat(meta["end"])
    if end <= last:
        return
    tag = f"add{last.isoformat().replace('-', '')}"
    _fetch_parts(directory, meta["symbols"], last + timedelta(days=1), end, tag)
    meta["end"] = end.isoformat()
    meta["appended"].append(tag)
    meta_path.write_text(json.dumps(meta))


def load_stocks(name: str) -> core.StockData:
    """The cached panel as day x symbol matrices (notebook `load_stocks`)."""
    directory = _stock_dir(name)
    parts = sorted(directory.glob("*.parquet"))
    if not parts:
        raise FileNotFoundError(f"No cached stock panel {name}; refresh it first")
    frames = [pd.read_parquet(p) for p in parts]
    frame = pd.concat(frames, ignore_index=True)
    if frame.duplicated(["symbol", "date"]).any():
        raise ValueError("Duplicate symbol-days across stock parts")
    days = sorted(frame["date"].unique())
    symbols = sorted(frame["symbol"].unique())
    day_index = pd.Index(days).get_indexer(frame["date"])
    symbol_index = pd.Index(symbols).get_indexer(frame["symbol"])
    shape = (len(days), len(symbols))
    close, raw_close, dollar_volume = (np.full(shape, np.nan) for _ in range(3))
    close[day_index, symbol_index] = frame["close_all"].to_numpy()
    raw_close[day_index, symbol_index] = frame["close_raw"].to_numpy()
    dollar_volume[day_index, symbol_index] = (frame["close_raw"] * frame["volume_raw"]).to_numpy()
    return core.StockData.from_matrices(days, symbols, close, raw_close, dollar_volume)


def latest_prices(symbols: list[str], feed: str) -> dict[str, float]:
    """Last trade price per symbol from the snapshot endpoint."""
    prices = {}
    for i in range(0, len(symbols), SYMBOLS_PER_REQUEST):
        chunk = symbols[i:i + SYMBOLS_PER_REQUEST]
        snaps = get_json(f"{DATA_URL}/v2/stocks/snapshots", {"symbols": ",".join(chunk), "feed": feed})
        for symbol, snap in (snaps or {}).items():
            trade = (snap or {}).get("latestTrade") or {}
            bar = (snap or {}).get("dailyBar") or (snap or {}).get("prevDailyBar") or {}
            price = trade.get("p") or bar.get("c")
            if price:
                prices[symbol] = float(price)
    return prices
