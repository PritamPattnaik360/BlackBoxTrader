"""
One view of every trading method's progress, for the Strategies page (GET /api/v1/progress).

  accounts   the bot's paper account and the risk-managed blend's own paper account (Alpaca
             portfolio history: what really happened, fills and costs included)
  shadow     the strategies recorded nightly by scripts/shadow.py with no orders sent
             (data/shadow/shadow.db: daily returns and the holdings each one decided)
  benchmark  SPY held, close to close, over the last year (Alpaca daily bars)
  expected   what each method's research said to expect, so the forward record can be judged against it
  add-ons    signal factors and entry filters, with whether they are on
  rejected   ideas that were tested and dropped, with the reason

Everything here only reads: nothing places or changes orders.
"""
from __future__ import annotations

import csv
import json
import logging
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import settings

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]
SHADOW_DB = ROOT / "data" / "shadow" / "shadow.db"
SHADOW_BACKTEST = ROOT / "data" / "shadow" / "backtest_sp500.json"
BLEND_PERIODS = ROOT / "data" / "cache" / "blend" / "backtest" / "periods.csv"
ET = ZoneInfo("America/New_York")
CACHE_SECONDS = 60

_cache: dict = {"at": 0.0, "data": None}


# ------------------------------------------------------------------------------------------------
# what each method is (plain language), and what its research said to expect
# ------------------------------------------------------------------------------------------------

SHADOW_INFO: dict[str, dict] = {
    "spy_hold":        dict(name="SPY buy & hold", family="Benchmark",
                            about="Holds the S&P 500 all the time. Every other method should be judged against this."),
    "spy_trend200":    dict(name="SPY 200-day trend", family="Trend",
                            about="Holds SPY while it closes above its 200-day average, otherwise cash."),
    "weekly_reversal": dict(name="Weekly losers rebound", family="Mean reversion",
                            about="Buys the 20 biggest 5-day losers at the week's last close and holds them a week."),
    "momentum_12_1":   dict(name="12-1 month momentum", family="Momentum",
                            about="Holds the 20 strongest stocks of the past year (skipping the last month), rebalanced monthly."),
    "shock_drift":     dict(name="Post-news drift", family="Momentum",
                            about="Buys stocks that jumped 4%+ more than SPY on 3x volume and holds them 20 sessions."),
    "vol_target":      dict(name="Volatility-targeted SPY", family="Risk control",
                            about="Holds SPY sized to 15% yearly volatility (less in turbulent markets, never leveraged)."),
    "asset_class_momentum": dict(name="Asset-class momentum", family="Rotation",
                            about="Holds the top 3 of 8 asset classes (stocks, bonds, gold, real estate...) by 6-month return, if positive."),
    "low_volatility":  dict(name="Low-volatility stocks", family="Defensive",
                            about="Holds the 10 calmest of 2005's largest stocks, rebalanced monthly."),
    "trend_switch":    dict(name="Stocks/bonds trend switch", family="Trend",
                            about="Holds SPY while it is above its 150-day average, otherwise intermediate Treasuries (IEF)."),
    "near_52w_high":   dict(name="Near 52-week high", family="Momentum",
                            about="Holds the 10 large stocks closest to their 52-week high while SPY is in an uptrend."),
    "trend_risk_parity": dict(name="Trend risk parity", family="Trend",
                            about="Each of 8 asset classes held while above its average, sized by inverse volatility."),
    "breadth_timing":  dict(name="Breadth timing", family="Trend",
                            about="Holds all of 2005's largest stocks while at least half are above their 200-day average."),
    "low_vol_trend":   dict(name="Low-vol with trend filter", family="Defensive",
                            about="Low-volatility stocks, but in cash while SPY is below its 200-day average."),
    "ibs_reversion":   dict(name="Index dip buying (IBS)", family="Mean reversion",
                            about="Buys index ETFs that close near the day's low in an uptrend; sells on a close above yesterday's high."),
    "sector_momentum": dict(name="Sector momentum", family="Rotation",
                            about="Holds the 4 strongest SPDR sectors over 12 months, each only above its 200-day average."),
    "bond_gold_trend": dict(name="Bonds & gold trend", family="Trend",
                            about="TLT, IEF and GLD, a third each, each held while above its 150-day average."),
    "xs_momentum":     dict(name="Large-cap momentum", family="Momentum",
                            about="Holds the 10 strongest of 2005's largest stocks over 6 months, with a SPY trend filter."),
    "dual_momentum":   dict(name="Dual momentum", family="Rotation",
                            about="US or international stocks, whichever is stronger over 6 months; bonds when both trail bonds."),
    "canary_momentum": dict(name="Canary momentum", family="Rotation",
                            about="Holds the 2 strongest asset classes; moves to bonds as emerging markets and Treasuries weaken."),
    "accelerating_momentum": dict(name="Accelerating momentum", family="Rotation",
                            about="US or international stocks, whichever has risen more over 1, 3 and 6 months; bonds when both fall."),
}
ORIGINAL_SHADOW = ["spy_hold", "spy_trend200", "weekly_reversal", "momentum_12_1", "shock_drift"]

# Walk-forward lab, real prices, out of sample 2011-2026 (docs/walk_forward_results.md, Dec 25, 2026).
# The lab ran on GitHub Actions, so its JSON isn't on this machine; these are copied from that report.
WALK_FORWARD = [
    # strategy, passed, OOS CAGR %, OOS Sharpe, max DD %
    ("vol_target", True, 10.4, 0.84, -19.8),
    ("asset_class_momentum", True, 9.0, 0.84, -19.6),
    ("low_volatility", True, 10.5, 0.83, -25.0),
    ("trend_switch", True, 9.6, 0.78, -31.5),
    ("near_52w_high", True, 9.2, 0.76, -17.1),
    ("trend_risk_parity", True, 3.8, 0.74, -7.8),
    ("breadth_timing", True, 8.2, 0.70, -27.4),
    ("low_vol_trend", True, 6.8, 0.68, -15.4),
    ("ibs_reversion", True, 4.4, 0.66, -15.4),
    ("sector_momentum", True, 8.3, 0.64, -20.2),
    ("bond_gold_trend", True, 4.1, 0.60, -15.4),
    ("xs_momentum", True, 7.9, 0.58, -23.7),
    ("dual_momentum", True, 6.7, 0.55, -31.0),
    ("pullback_in_uptrend", False, 5.4, 0.52, -16.3),
    ("short_term_reversal", False, 6.5, 0.42, -38.0),
    ("turn_of_month", False, 3.2, 0.39, -22.3),
    ("rsi2_etf", False, 1.8, 0.32, -16.1),
    ("vix_spike", False, 0.1, 0.06, -42.1),
    # round two (docs/strategy_round_two.md, Dec 26, 2026): only the two that are shadowed
    ("accelerating_momentum", True, 10.4, 0.80, -25.8),
    ("canary_momentum", True, 6.8, 0.68, -21.4),
]
WALK_FORWARD_SPY = dict(cagr_pct=13.4, sharpe=0.85, max_dd_pct=-32.0)

REJECTED = [
    dict(name="Day-trade entry rules (the bot's own signal)", tested="2026-12-18",
         verdict="Lost money in every year of a 5-year, 534-stock replay (-1.7 to -2.8 bps a day). "
                 "No stop or target variant fixed it."),
    dict(name="Meta-model filter on the bot's trades", tested="2026-12-18",
         verdict="Improved the holdout a little but failed the significance test; not used."),
    dict(name="Headline sentiment models (rules, logistic, neural net)", tested="2026-12-18",
         verdict="No better than a coin flip (AUC ~0.50) on 75,000 headlines at the bot's speed."),
    dict(name="Volatility-band day trades (calm vs. wild stocks)", tested="2026-12-18",
         verdict="Wins and losses grow together; no band was reliably profitable."),
    dict(name="SPY last-half-hour momentum", tested="2026-12-18",
         verdict="Called the direction right 48-49% of the time; the last half hour is about flat."),
    dict(name="Stocks-in-play opening-range breakout", tested="2026-12-18",
         verdict="Looked profitable on 5-minute bars, loses on 1-minute bars (the tight stop is hit first)."),
    dict(name="Short entries in bear markets", tested="2026-12-18",
         verdict="No market check made them pay; past gains came only from the market falling."),
    dict(name="5 walk-forward candidates", tested="2026-12-25",
         verdict="pullback_in_uptrend, short_term_reversal, turn_of_month, rsi2_etf and vix_spike failed the "
                 "fixed pass rule (mostly: losses once costs are tripled)."),
    dict(name="6 economy-news and macro timing strategies", tested="2026-12-26",
         verdict="None beat a fixed stock/bond mix with the same average exposure; news did not lead the indicators."),
    dict(name="10 round-two portfolio strategies", tested="2026-12-26",
         verdict="All made money, but none beat a no-skill portfolio of the same assets on risk-adjusted return."),
]


# ------------------------------------------------------------------------------------------------
# helpers
# ------------------------------------------------------------------------------------------------

def _get(url: str, key: str, secret: str) -> dict:
    req = urllib.request.Request(url, headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _stats(returns: list[tuple[str, float]]) -> dict:
    """Total, last day, max drawdown, best/worst day and share of up days from daily returns."""
    if not returns:
        return dict(days=0, total_pct=None, last_pct=None, max_dd_pct=None, best_pct=None, worst_pct=None,
                    up_pct=None, sharpe=None, started=None, last_day=None)
    growth, peak, dd = 1.0, 1.0, 0.0
    rs = [r for _, r in returns]
    for r in rs:
        growth *= 1 + r
        peak = max(peak, growth)
        dd = min(dd, growth / peak - 1)
    n = len(rs)
    mean = sum(rs) / n
    sd = (sum((r - mean) ** 2 for r in rs) / (n - 1)) ** 0.5 if n > 1 else 0.0
    return dict(
        days=n, total_pct=round((growth - 1) * 100, 2), last_pct=round(rs[-1] * 100, 2),
        max_dd_pct=round(dd * 100, 2), best_pct=round(max(rs) * 100, 2), worst_pct=round(min(rs) * 100, 2),
        up_pct=round(sum(r > 0 for r in rs) / n * 100), started=returns[0][0], last_day=returns[-1][0],
        # a Sharpe on a few weeks is noise; only report it from 3 months of data
        sharpe=round(mean / sd * 252 ** 0.5, 2) if n >= 63 and sd > 0 else None,
    )


def _account_history(key: str, secret: str) -> tuple[list[tuple[str, float]], dict | None]:
    """Daily returns from Alpaca's portfolio history (each day's P&L over the prior close's equity),
    plus the current account. Days before the account had money are skipped."""
    base = settings.alpaca_base_url.rstrip("/")
    q = urllib.parse.urlencode({"period": "1A", "timeframe": "1D"})
    h = _get(f"{base}/v2/account/portfolio/history?{q}", key, secret)
    ts, eq, pl = h.get("timestamp") or [], h.get("equity") or [], h.get("profit_loss") or []
    out = []
    for i in range(1, len(ts)):
        if eq[i - 1] and eq[i - 1] > 0 and pl[i] is not None:
            d = datetime.fromtimestamp(ts[i], ET).date().isoformat()
            out.append((d, float(pl[i]) / float(eq[i - 1])))
    acct = _get(f"{base}/v2/account", key, secret)
    return out, acct


def _today_pct(acct: dict | None) -> float | None:
    try:
        eq, last = float(acct["equity"]), float(acct["last_equity"])
        return round((eq / last - 1) * 100, 2) if last > 0 else None
    except Exception:
        return None


def _spy_returns() -> list[tuple[str, float]]:
    """SPY close-to-close over the last year (split/dividend adjusted), for comparison."""
    start = (date.today() - timedelta(days=380)).isoformat()
    end = (datetime.utcnow() - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode(dict(symbols="SPY", timeframe="1Day", start=start, end=end, limit=1000,
                                    adjustment="all", feed="sip"))
    page = _get(f"{settings.alpaca_data_url.rstrip('/')}/v2/stocks/bars?{q}",
                settings.alpaca_api_key, settings.alpaca_secret_key)
    bars = (page.get("bars") or {}).get("SPY") or []
    closes = [(datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(ET).date().isoformat(), b["c"])
              for b in bars]
    return [(d, c / pc - 1) for (d, c), (_, pc) in zip(closes[1:], closes[:-1])]


def _round_returns(returns: list[tuple[str, float]]) -> list[list]:
    return [[d, round(r, 6)] for d, r in returns]


# ------------------------------------------------------------------------------------------------
# sources
# ------------------------------------------------------------------------------------------------

def _shadow_backtest() -> dict:
    try:
        d = json.loads(SHADOW_BACKTEST.read_text())
        out = {}
        for name, rep in d.items():
            h = rep["periods"]["holdout"]
            out[name] = dict(source="Backtest, 2025-26 holdout", cagr_pct=h["ann_ret_pct"], sharpe=h["sharpe"],
                             max_dd_pct=h["max_dd_pct"])
        return out
    except Exception:
        return {}


def _blend_expected() -> dict | None:
    try:
        with BLEND_PERIODS.open() as f:
            for row in csv.DictReader(f):
                if row["version"].startswith("blend") and row["period"] == "full":
                    return dict(source="Backtest 2018-2026, after costs", cagr_pct=round(float(row["net_cagr"]) * 100, 1),
                                sharpe=round(float(row["net_sharpe"]), 2),
                                max_dd_pct=round(float(row["max_dd"]) * 100, 1))
    except Exception:
        pass
    return None


def _shadow() -> tuple[list[dict], dict]:
    """Shadow strategies' daily returns and latest holdings, and the ledger's own copy of the bot."""
    if not SHADOW_DB.exists():
        return [], {}
    con = sqlite3.connect(f"file:{SHADOW_DB}?mode=ro", uri=True)
    try:
        rows = con.execute("select day, strategy, ret from daily order by day").fetchall()
        targets = con.execute(
            "select t.strategy, t.asof, t.weights from targets t join "
            "(select strategy, max(asof) m from targets group by strategy) x "
            "on t.strategy = x.strategy and t.asof = x.m").fetchall()
        first = dict(con.execute("select strategy, min(asof) from targets group by strategy").fetchall())
    finally:
        con.close()
    series: dict[str, list] = {}
    for d, s, r in rows:
        if r is not None:
            series.setdefault(s, []).append((d, float(r)))
    expected = _shadow_backtest()
    wf = {name: (ok, cagr, sh, dd) for name, ok, cagr, sh, dd in WALK_FORWARD}
    out = []
    latest = {name: (asof, weights) for name, asof, weights in targets}
    # every configured shadow strategy, including ones that haven't made their first decision yet
    names = list(SHADOW_INFO) + [n for n in latest if n not in SHADOW_INFO]
    for name in names:
        asof, weights = latest.get(name, (None, "{}"))
        info = SHADOW_INFO.get(name, dict(name=name, family="Other", about=""))
        w = json.loads(weights)
        holdings = sorted(({"symbol": k, "weight": round(v, 4)} for k, v in w.items()), key=lambda x: -x["weight"])
        if name in wf:
            _, cagr, sh, dd = wf[name]
            exp = dict(source="Walk-forward 2011-2026, out of sample", cagr_pct=cagr, sharpe=sh, max_dd_pct=dd)
        else:
            exp = expected.get(name)
        st = _stats(series.get(name, []))
        out.append(dict(
            id=name, name=info["name"], family=info["family"], about=info["about"],
            kind="shadow", status="shadow" if asof else "starting",
            status_note=("Recorded nightly at 5 pm ET, no orders sent" if st["days"] else
                         f"First decision made {asof}; scored after the next session closes" if asof else
                         "Added Dec 25: first decision at the next session's close"),
            group="Walk-forward passers" if name in wf else "Classic strategies",
            recording_since=first.get(name), holdings_asof=asof, invested_pct=round(sum(w.values()) * 100, 1),
            holdings=holdings[:25], n_holdings=len(holdings),
            expected=exp, returns=_round_returns(series.get(name, [])), **st,
        ))
    order = {n: i for i, n in enumerate(list(SHADOW_INFO))}
    out.sort(key=lambda m: order.get(m["id"], 99))
    return out, series


def _bot(journal: dict) -> dict:
    method = dict(id="bot", name="Day-trading bot", family="Day trading", kind="account",
                  about="The autopilot: scans stocks every few minutes and opens same-day trades with a stop and "
                        "target, closed by 15:50 ET. Runs on the main Alpaca paper account.",
                  group="Paper accounts",
                  expected=dict(source="Replay 2022-2026 (534 stocks)", cagr_pct=None, sharpe=None, max_dd_pct=None,
                                note="Lost money in every year (-1.7 to -2.8 bps a day). Kept running to collect data."),
                  journal=journal)
    try:
        rets, acct = _account_history(settings.alpaca_api_key, settings.alpaca_secret_key)
        from app.services.trading_engine.executor import is_autonomous   # here: avoids an import cycle at start-up
        auto = is_autonomous()
        method.update(status="trading" if auto else "off",
                      status_note=f"{settings.trading_mode.upper()} account, autopilot {'on' if auto else 'off'}",
                      equity=float(acct["equity"]), today_pct=_today_pct(acct), returns=_round_returns(rets),
                      **_stats(rets))
    except Exception as e:
        logger.warning(f"progress: bot account unavailable: {e}")
        method.update(status="error", status_note=f"Account unavailable: {e}", returns=[], **_stats([]))
    return method


def _blend() -> dict:
    method = dict(id="blend", name="Risk-managed blend", family="Blend", kind="account",
                  about="Three parts in one account: SPY/QQQ noise-band day trades, a volatility-managed S&P 500 "
                        "position (VOO) and long/short stock momentum, weighted by inverse volatility each month. "
                        "Closes everything and halts after a 5.4% drop from its high.",
                  group="Paper accounts", expected=_blend_expected())
    if not settings.blend_enabled:
        method.update(status="off", status_note="Off (BLEND_ENABLED=false)", returns=[], **_stats([]))
        return method
    try:
        from app.services.blend import live
        st = live.status()
        s = st.get("state") or {}
        rb = s.get("rebalance") or {}
        mom = s.get("momentum") or {}
        if s.get("halted"):
            status, note = "halted", f"Halted: {s.get('halt_reason')}"
        elif st.get("worker"):
            status, note = "starting", f"Working: {st['worker']}"
        elif not s.get("initialized"):
            status, note = "starting", f"Waiting for its first trades ({rb.get('trade_date') or 'next session'})"
        else:
            status, note = "trading", "Separate paper account" if st.get("account") == "separate" else "Main account"
        method.update(
            status=status, status_note=note, equity=st.get("equity"),
            sleeves=dict(
                weights=s.get("weights") or rb.get("weights"),
                vol_weight=s.get("vol_weight") or rb.get("vol_weight"),
                positions=st.get("positions"),
                momentum_planned=dict(long=mom.get("long"), short=mom.get("short"), fill_date=mom.get("fill_date"))
                if mom else None,
                drawdown=s.get("drawdown"), stop_drawdown=st.get("stop_drawdown"),
            ),
        )
        if settings.blend_alpaca_api_key and not settings.blend_use_main_account:
            rets, acct = _account_history(settings.blend_alpaca_api_key, settings.blend_alpaca_secret_key)
            # a fresh account's history is flat zeros until it trades; start from its first real move
            while rets and rets[0][1] == 0.0:
                rets = rets[1:]
            method.update(today_pct=_today_pct(acct), returns=_round_returns(rets), **_stats(rets))
        else:
            method.update(returns=[], **_stats([]))
    except Exception as e:
        logger.warning(f"progress: blend unavailable: {e}")
        method.update(status="error", status_note=f"Unavailable: {e}", returns=[], **_stats([]))
    return method


def _addons() -> list[dict]:
    s = settings
    out = [
        dict(name="Indicator factor", detail="ADX/Supertrend trend, money flow and oscillators in the live score",
             on=s.indicator_signal_weight > 0, value=f"weight {s.indicator_signal_weight:g}"),
        dict(name="Strategy votes", detail="5 backtested daily strategies vote in the live score",
             on=s.strategy_signal_weight > 0, value=f"weight {s.strategy_signal_weight:g}"),
        dict(name="Local LLM signal", detail="Ollama model as a signal input (slow)", on=bool(s.llm_signal_enabled),
             value="on" if s.llm_signal_enabled else "off"),
        dict(name="Nightly self-learning", detail="Adjusts weights and day-trade settings from results",
             on=bool(s.learning_enabled), value="on" if s.learning_enabled else "off"),
    ]
    for key, label in [("event_filter_mode", "Economic-event filter"), ("earnings_filter_mode", "Earnings filter"),
                       ("red_flag_filter_mode", "Red-flag headline filter"), ("news_shock_filter_mode", "News-shock filter"),
                       ("spy_breadth_filter_mode", "SPY/breadth filter"), ("news_bias_mode", "News vote in market bias")]:
        mode = getattr(s, key, "off")
        out.append(dict(name=label, detail="log = records what it would block, enforce = blocks",
                        on=mode == "enforce", value=mode))
    return out


async def _journal_stats() -> dict:
    """Closed day trades from the bot's journal: overall and the last 30 days."""
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.models.day_trade import DayTrade
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(select(DayTrade.exit_time, DayTrade.pnl).where(DayTrade.status == "closed"))).all()

    def summary(items):
        pnls = [p for _, p in items if p is not None]
        if not pnls:
            return dict(trades=0, win_pct=None, total_pnl=0.0, avg_pnl=None)
        return dict(trades=len(pnls), win_pct=round(sum(p > 0 for p in pnls) / len(pnls) * 100),
                    total_pnl=round(sum(pnls), 2), avg_pnl=round(sum(pnls) / len(pnls), 2))
    cutoff = datetime.now(ET) - timedelta(days=30)
    recent = [(t, p) for t, p in rows if t is not None and (t if t.tzinfo else t.replace(tzinfo=ET)) >= cutoff]
    return dict(all=summary(rows), last_30d=summary(recent))


def _build_sync(journal: dict) -> dict:
    methods = [_bot(journal), _blend()]
    shadow, _ = _shadow()
    methods += shadow
    try:
        spy = _spy_returns()
    except Exception as e:
        logger.warning(f"progress: SPY bars unavailable: {e}")
        spy = []
    wf = [dict(id=n, name=SHADOW_INFO.get(n, {}).get("name", n), passed=ok, cagr_pct=c, sharpe=s, max_dd_pct=d,
               shadowed=n in SHADOW_INFO) for n, ok, c, s, d in WALK_FORWARD]
    return dict(
        updated_at=datetime.now(ET).isoformat(timespec="seconds"),
        methods=methods,
        benchmark=dict(id="spy", name="SPY (benchmark)", returns=_round_returns(spy), **_stats(spy)),
        addons=_addons(),
        research=dict(walk_forward=wf, walk_forward_spy=WALK_FORWARD_SPY, rejected=REJECTED),
    )


async def progress(force: bool = False) -> dict:
    import asyncio
    if not force and _cache["data"] is not None and time.time() - _cache["at"] < CACHE_SECONDS:
        return _cache["data"]
    try:
        journal = await _journal_stats()
    except Exception as e:
        logger.warning(f"progress: journal unavailable: {e}")
        journal = {}
    data = await asyncio.to_thread(_build_sync, journal)
    _cache.update(at=time.time(), data=data)
    return data
