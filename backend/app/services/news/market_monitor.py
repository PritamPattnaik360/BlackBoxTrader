"""
Market news monitor: the market-wide headline mood, every 5 minutes during the trading day.

Input: market and economy headlines from keyless RSS feeds (Google News, CNBC; news_fetcher.market_rss)
plus Alpaca's general news feed. Each headline is scored by the built-in rule scorer
(nlp_engine.sentiment, no outside model) and tagged by nlp_engine.headline_tags.

  score   weighted mean of headline scores over the last 6 hours, -1..+1. Headlines about the economy
          (Fed, inflation, jobs, tariffs, war, banks, shutdown, recession) count 3x, other market
          headlines 1x, and single-company news from Alpaca 0.2x. A headline's weight halves every 2 hours.
  shock   a burst of bad market-wide news: 3+ strongly negative economy headlines in 30 minutes, or the
          last 30 minutes' mood at -0.5 or lower (from at least 2 headlines).

State is kept in memory and saved to data/cache/market_news.json, so a restart doesn't lose the window.
"""
import json
import logging
import re
import threading
import time
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.nlp_engine import headline_tags, sentiment
from app.services.nlp_engine.news_fetcher import alpaca_news, market_rss

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
SNAPSHOT_PATH = Path(__file__).resolve().parents[4] / "data" / "cache" / "market_news.json"

WINDOW_H = 6
HALF_LIFE_H = 2
MACRO_WEIGHT = 3.0
COMPANY_WEIGHT = 0.2     # Alpaca items about one company, not the market
SHOCK_WINDOW_S = 30 * 60
SHOCK_HEADLINE = -0.5        # a "strongly negative" headline
SHOCK_COUNT = 3
SHOCK_MOOD = -0.5
SHOCK_MIN_ITEMS = 2
STALE_AFTER_S = 15 * 60      # older state than this is not trusted by the filter
RUN_FROM, RUN_UNTIL = dtime(7, 0), dtime(16, 30)

_lock = threading.Lock()
_items: dict[str, dict] = {}         # normalised title -> headline record
_state: dict = {}                    # last computed summary
_loaded = False


_PUBLISHER = re.compile(r"\s+[-–—|]\s+[^-–—|]{2,40}$")
_MARKET_WORDS = re.compile(r"\b(stocks|wall street|s&p 500|dow|nasdaq composite|stock market|equities|"
                           r"treasury yields?|bond yields?|futures)\b", re.IGNORECASE)


def _key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _PUBLISHER.sub("", title).lower()).strip()[:160]


def _base_weight(item: dict, macro: set) -> float:
    if macro:
        return MACRO_WEIGHT
    if not str(item.get("source", "")).startswith("alpaca") or _MARKET_WORDS.search(item["title"]):
        return 1.0
    return COMPANY_WEIGHT


def _record(item: dict) -> dict:
    title = _PUBLISHER.sub("", item["title"]) if not str(item.get("source", "")).startswith("alpaca") else item["title"]
    tags = headline_tags.tag(title)
    macro = tags & headline_tags.MACRO
    return {
        "title": title, "source": item.get("source", ""), "url": item.get("url"),
        "published_at": float(item["published_at"]), "symbols": item.get("symbols") or [],
        "score": round(sentiment.score_text(title), 3),
        "tags": sorted(tags), "macro": sorted(macro), "base_weight": _base_weight(item, macro),
        "red_flags": sorted(tags & headline_tags.RED_FLAGS),
    }


def _weight(rec: dict, now: float) -> float:
    age_h = max(0.0, now - rec["published_at"]) / 3600
    return rec.get("base_weight", 1.0) * 0.5 ** (age_h / HALF_LIFE_H)


def summarize(items: list[dict], now: float) -> dict:
    """The mood and shock flag from headline records (pure; used by poll() and tests)."""
    live = [r for r in items if now - r["published_at"] <= WINDOW_H * 3600]
    tw = sum(_weight(r, now) for r in live)
    score = sum(_weight(r, now) * r["score"] for r in live) / tw if tw else 0.0

    recent = [r for r in live if now - r["published_at"] <= SHOCK_WINDOW_S]
    bad_macro = [r for r in recent if r["macro"] and r["score"] <= SHOCK_HEADLINE]
    rw = sum(_weight(r, now) for r in recent)
    recent_mood = sum(_weight(r, now) * r["score"] for r in recent) / rw if rw else 0.0
    reasons = []
    if len(bad_macro) >= SHOCK_COUNT:
        reasons.append(f"{len(bad_macro)} strongly negative economy headlines in 30 min")
    if len(recent) >= SHOCK_MIN_ITEMS and recent_mood <= SHOCK_MOOD:
        reasons.append(f"last 30 min mood {recent_mood:+.2f} over {len(recent)} headlines")

    ranked = sorted(live, key=lambda r: abs(r["score"]) * _weight(r, now), reverse=True)
    return {
        "score": round(score, 3), "recent_mood": round(recent_mood, 3),
        "shock": bool(reasons), "shock_reason": "; ".join(reasons) or None,
        "headline_count": len(live), "macro_count": sum(1 for r in live if r["macro"]),
        "top": ranked[:12],
        "latest": sorted(live, key=lambda r: r["published_at"], reverse=True)[:20],
        "updated_at": now,
    }


def _load_snapshot() -> None:
    global _loaded, _state
    if _loaded:
        return
    _loaded = True
    try:
        snap = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        for r in snap.get("items", []):
            _items[_key(r["title"])] = r
        _state = snap.get("state") or {}
    except (OSError, ValueError):
        pass


def _save_snapshot() -> None:
    try:
        SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SNAPSHOT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"items": list(_items.values()), "state": _state}), encoding="utf-8")
        tmp.replace(SNAPSHOT_PATH)
    except OSError as e:
        logger.debug(f"[NEWS] snapshot not saved: {e}")


def poll(now: float | None = None) -> dict:
    """Blocking. Fetch new headlines, update the window, recompute. Returns the summary."""
    global _state
    now = now or time.time()
    fetched = market_rss(WINDOW_H) + alpaca_news(None, hours=WINDOW_H, limit=50)
    with _lock:
        _load_snapshot()
        new = 0
        for item in fetched:
            k = _key(item["title"])
            if k and k not in _items:
                _items[k] = _record(item)
                new += 1
        for k in [k for k, r in _items.items() if now - r["published_at"] > WINDOW_H * 3600]:
            del _items[k]
        was_shock = bool(_state.get("shock"))
        _state = summarize(list(_items.values()), now)
        _save_snapshot()
        state = dict(_state)
    if state["shock"] and not was_shock:
        logger.warning(f"[NEWS] market news shock: {state['shock_reason']}")
        _alert_shock(state)
    elif was_shock and not state["shock"]:
        logger.info("[NEWS] market news shock over")
    logger.info(f"[NEWS] market mood {state['score']:+.2f} from {state['headline_count']} headlines "
                f"({new} new, {state['macro_count']} economy)")
    return state


def _alert_shock(s: dict) -> None:
    try:
        from app.services.alerts import notifier
        lines = [f"{s['shock_reason']}.",
                 f"Market mood {s['score']:+.2f}; last 30 min {s['recent_mood']:+.2f}.", "", "Top headlines:"]
        lines += [f"  {r['score']:+.2f}  {r['title']}" for r in s.get("top", [])[:8]]
        notifier.notify("Market news shock", "\n".join(lines) + "\n", key="news_shock")
    except Exception as e:
        logger.debug(f"[ALERT] shock alert not sent: {e}")


def state() -> dict:
    """Last summary (no network). Empty dict before the first poll."""
    with _lock:
        _load_snapshot()
        return dict(_state)


def fresh_state(max_age_s: float = STALE_AFTER_S) -> dict | None:
    s = state()
    if not s or time.time() - s.get("updated_at", 0) > max_age_s:
        return None
    return s


def in_hours(now_et: datetime) -> bool:
    return now_et.weekday() < 5 and RUN_FROM <= now_et.time() <= RUN_UNTIL


def poll_if_in_hours() -> dict | None:
    """Scheduler entry point: poll on weekdays 07:00-16:30 ET."""
    if not in_hours(datetime.now(ET)):
        return None
    return poll()
