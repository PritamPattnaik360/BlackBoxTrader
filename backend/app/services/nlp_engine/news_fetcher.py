import httpx
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from app.config import settings

logger = logging.getLogger(__name__)


ALPACA_CACHE_SECONDS = 120   # the scan, the red-flag filter and the market monitor all ask for the same ticker
ALPACA_LOOKBACK_HOURS = 24
_alpaca_client = None
_alpaca_cache: dict[str, tuple[float, list[dict]]] = {}


def _news_client():
    global _alpaca_client
    if _alpaca_client is None:
        from alpaca.data.historical.news import NewsClient
        _alpaca_client = NewsClient(settings.alpaca_api_key, settings.alpaca_secret_key)
    return _alpaca_client


def alpaca_news(symbols: str | None, hours: float = ALPACA_LOOKBACK_HOURS, limit: int = 30) -> list[dict]:
    """
    Blocking. Alpaca news from the last `hours` hours: one ticker, a comma-separated list, or
    None for the general market feed. Newest first; [] on any error. Cached for 2 minutes.
    """
    if not settings.alpaca_api_key:
        return []
    import time
    key = f"{symbols}|{hours}|{limit}"
    hit = _alpaca_cache.get(key)
    if hit and time.time() - hit[0] < ALPACA_CACHE_SECONDS:
        return hit[1]
    try:
        from alpaca.data.requests import NewsRequest
        req = NewsRequest(symbols=symbols, start=datetime.now(timezone.utc) - timedelta(hours=hours), limit=limit)
        items = _news_client().get_news(req).data.get("news", [])
    except Exception as e:
        logger.debug(f"Alpaca news error for {symbols}: {e}")
        return []
    out = [{
        "title": n.headline.strip(),
        "summary": (n.summary or "").strip(),
        "source": f"alpaca:{n.source}" if n.source else "alpaca",
        "published_at": n.created_at.timestamp(),
        "symbols": list(n.symbols or []),
        "ticker": symbols if symbols and "," not in symbols else None,
        "url": n.url,
    } for n in items if n.headline]
    _alpaca_cache[key] = (time.time(), out)
    return out


# Market-wide news for the market monitor. Alpaca's general feed is mostly company press releases and
# analyst notes, with little on the Fed, inflation or the economy, so these keyless RSS feeds carry that.
MARKET_RSS = (
    ("google", "https://news.google.com/rss/search?q=%22stock+market%22+OR+%22Wall+Street%22+OR+"
               "%22Federal+Reserve%22+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("cnbc", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("cnbc", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
)
_market_rss_cache: dict[str, tuple[float, list[dict]]] = {}


def parse_rss(content: bytes, source: str, cutoff: datetime) -> list[dict]:
    """RSS <item>s newer than cutoff, in the shared news-item shape (undated items are skipped)."""
    from email.utils import parsedate_to_datetime
    from xml.etree import ElementTree
    out = []
    for item in ElementTree.fromstring(content).iter("item"):
        title = (item.findtext("title") or "").strip()
        try:
            ts = parsedate_to_datetime(item.findtext("pubDate") or "")
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if not title or ts < cutoff:
            continue
        out.append({"title": title, "summary": "", "source": source, "published_at": ts.timestamp(),
                    "symbols": [], "ticker": None, "url": (item.findtext("link") or "").strip() or None})
    return out


def market_rss(hours: float = 6) -> list[dict]:
    """Blocking. Market and economy headlines from MARKET_RSS from the last `hours` hours.
    Each feed is cached for 2 minutes; a feed that fails is skipped."""
    import time
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    out: list[dict] = []
    for source, url in MARKET_RSS:
        hit = _market_rss_cache.get(url)
        if hit and time.time() - hit[0] < ALPACA_CACHE_SECONDS:
            items = hit[1]
        else:
            try:
                r = httpx.get(url, timeout=10, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"})
                r.raise_for_status()
                items = parse_rss(r.content, source, datetime.now(timezone.utc) - timedelta(hours=24))
            except Exception as e:
                logger.debug(f"market RSS {source} failed: {e}")
                continue
            _market_rss_cache[url] = (time.time(), items)
        out.extend(i for i in items if i["published_at"] >= cutoff.timestamp())
    return out


async def _fetch_alpaca(ticker: str) -> list[dict]:
    return await asyncio.to_thread(alpaca_news, ticker)


async def fetch_news(ticker: str) -> list[dict]:
    """Alpaca News first (uses the trading keys). It often has only a few items a day for a stock, so
    below MIN_ITEMS it is topped up from NewsAPI → GNews → yfinance → RSS, without repeating titles."""
    articles = await _fetch_alpaca(ticker)
    if len(articles) >= MIN_ITEMS:
        return articles
    extra: list[dict] = []
    for fetch in (_fetch_newsapi, _fetch_gnews, _fetch_yfinance_news, _fetch_rss):
        extra = await fetch(ticker)
        if extra:
            break
    seen = {_norm_title(a["title"]) for a in articles}
    for a in extra:
        if _norm_title(a.get("title", "")) not in seen:
            seen.add(_norm_title(a["title"]))
            articles.append(a)
    return articles


MIN_ITEMS = 5


def _norm_title(title: str) -> str:
    import re
    # RSS titles often end in " - Publisher"; compare on the words only
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"\s+-\s+[^-]+$", "", title.lower())).strip()


_RSS_URLS = (
    ("yahoo-finance", "https://feeds.finance.yahoo.com/rss/2.0/headline?s={t}&region=US&lang=en-US"),
    ("google-news", "https://news.google.com/rss/search?q={t}+stock+when:1d&hl=en-US&gl=US&ceid=US:en"),
)


async def _fetch_rss(ticker: str) -> list[dict]:
    """Keyless fallback: Yahoo Finance then Google News RSS headlines (last ~24h)."""
    from email.utils import parsedate_to_datetime
    from xml.etree import ElementTree
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    for source, tmpl in _RSS_URLS:
        try:
            async with httpx.AsyncClient(timeout=8, follow_redirects=True,
                                         headers={"User-Agent": "Mozilla/5.0"}) as client:
                r = await client.get(tmpl.format(t=ticker))
                r.raise_for_status()
            results = []
            for item in ElementTree.fromstring(r.content).iter("item"):
                title = (item.findtext("title") or "").strip()
                if not title:
                    continue
                try:
                    ts = parsedate_to_datetime(item.findtext("pubDate") or "")
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                except Exception:
                    ts = None
                if ts and ts < cutoff:
                    continue
                results.append({"title": title, "source": source,
                                "published_at": ts.timestamp() if ts else "", "ticker": ticker})
                if len(results) >= 20:
                    break
            if results:
                return results
        except Exception as e:
            logger.debug(f"{source} RSS error for {ticker}: {e}")
    return []


async def _fetch_yfinance_news(ticker: str) -> list[dict]:
    """
    yfinance Ticker.news returns recent articles with no API key.
    Handles both the legacy flat format and the newer nested content format.
    """
    try:
        import yfinance as yf
        t = await asyncio.to_thread(lambda: yf.Ticker(ticker))
        news = await asyncio.to_thread(lambda: t.news)
        if not news:
            return []
        results = []
        for item in news[:20]:
            # New yfinance format: data nested under "content"
            content = item.get("content") or {}
            title = (
                item.get("title")
                or content.get("title")
                or content.get("headline")
                or ""
            )
            if not title:
                continue
            pub_ts = (
                item.get("providerPublishTime")
                or item.get("published_at")
                or content.get("pubDate")
                or content.get("publishedAt")
            )
            source = (
                item.get("publisher")
                or (content.get("provider") or {}).get("displayName")
                or "yfinance"
            )
            # Convert ISO string timestamps to unix float
            if isinstance(pub_ts, str):
                try:
                    pub_ts = datetime.fromisoformat(pub_ts.replace("Z", "+00:00")).timestamp()
                except Exception:
                    pub_ts = None
            results.append({
                "title": title,
                "source": source,
                "published_at": float(pub_ts) if pub_ts else "",
                "ticker": ticker,
            })
        logger.debug(f"yfinance news: {len(results)} articles for {ticker}")
        return results
    except Exception as e:
        # The RSS fallback runs next; at WARNING this was one line per ticker per scan for weeks
        logger.debug(f"yfinance news error for {ticker}: {e}")
        return []


async def _fetch_newsapi(ticker: str) -> list[dict]:
    if not settings.newsapi_key:
        return []
    from_date = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    url = "https://newsapi.org/v2/everything"
    params = {
        "q": ticker,
        "from": from_date,
        "sortBy": "publishedAt",
        "language": "en",
        "apiKey": settings.newsapi_key,
        "pageSize": 20,
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, params=params)
            r.raise_for_status()
            data = r.json()
            return [
                {
                    "title": a.get("title", ""),
                    "source": a.get("source", {}).get("name", "newsapi"),
                    "published_at": a.get("publishedAt", ""),
                    "ticker": ticker,
                }
                for a in data.get("articles", [])
                if a.get("title")
            ]
    except Exception as e:
        logger.warning(f"NewsAPI error for {ticker}: {e}")
        return []


async def _fetch_gnews(ticker: str) -> list[dict]:
    if not settings.gnews_api_key:
        return []
    url = "https://gnews.io/api/v4/search"
    params = {
        "q": ticker,
        "lang": "en",
        "max": 10,
        "apikey": settings.gnews_api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, params=params)
            r.raise_for_status()
            data = r.json()
            return [
                {
                    "title": a.get("title", ""),
                    "source": a.get("source", {}).get("name", "gnews"),
                    "published_at": a.get("publishedAt", ""),
                    "ticker": ticker,
                }
                for a in data.get("articles", [])
                if a.get("title")
            ]
    except Exception as e:
        logger.warning(f"GNews error for {ticker}: {e}")
        return []
