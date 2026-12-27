"""
Shadow strategies: slower, published strategies run alongside the bot on the live market, with no
orders sent. Each evening the runner records what every strategy would hold from the next open,
scores the previous day with real prices, and stores the bot's real paper-account return beside them.
Decisions are written to the ledger when they're made and never recomputed, so the forward record
can't be flattered by hindsight.

The strategies are fixed in advance from the literature, not tuned on our data:
  spy_hold         SPY, always invested (the benchmark)
  spy_trend200     SPY while it closed above its 200-day average, otherwise cash
  weekly_reversal  the 20 biggest 5-day losers among our stocks, bought at the week's last close
                   (Lehmann 1990; Lo & MacKinlay 1990), held one week
  momentum_12_1    the 20 strongest stocks over the past 12 months skipping the latest month
                   (Jegadeesh & Titman 1993), rebalanced at each month's last close
  shock_drift      stocks that jumped >= 4% more than SPY on >= 3x their normal volume, held 20
                   sessions (post-announcement drift; volume-and-price stands in for earnings dates,
                   which Yahoo only gives with an extra HTML parser)
All are long only, 5% of the account a stock (100% for SPY), rest in cash, 5 bps a side on turnover.
Universe: the replay's stock list (today's members, so history has survivorship bias; the live record doesn't).

Added Dec 25, 2026: the 13 portfolio strategies that passed the walk-forward lab
(docs/walk_forward_results.md), each with the setting the lab chose from the years before 2026
(WF_PARAMS, fixed here, not re-tuned). They trade their own universes (index, sector and
asset-class ETFs, or 2005's largest stocks) with the weights in backtester/portfolio_strategies.py.
Their history is the lab's walk-forward record, so `backtest` covers only the five above.
Added Dec 26, 2026: canary_momentum and accelerating_momentum from round two, on the same terms.

    cd backend
    python ../scripts/shadow.py backtest [--sp500-only]   # history, 2021 -> now, judged like every other rule
    python ../scripts/shadow.py run          # once each weekday evening (pm2 cron), safe to repeat
    python ../scripts/shadow.py report       # forward record since the first run
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from app.config import settings  # noqa: E402
from app.services.backtester import intraday_replay as ir  # noqa: E402

REPLAY = ROOT / "data" / "cache" / "replay"
SHADOW = ROOT / "data" / "shadow"
LEDGER = SHADOW / "shadow.db"
ET = "America/New_York"
COST = ir.COST_PER_SIDE
SLOT = 0.05
TOP_N = 20
HOLD_DRIFT = 20
STRATEGIES = ["spy_hold", "spy_trend200", "weekly_reversal", "momentum_12_1", "shock_drift"]
ETFS = {"SPY", "QQQ"}
# Walk-forward passers, with the settings the lab picked on 2005-2025 ("Settings in use now").
WF_PARAMS = {
    "vol_target":           {"target_vol": 0.15},
    "asset_class_momentum": {"top_k": 3, "lookback_months": 6},
    "low_volatility":       {"top_k": 10, "vol_days": 126},
    "trend_switch":         {"sma_days": 150},
    "near_52w_high":        {"top_k": 10},
    "trend_risk_parity":    {"sma_days": 200, "vol_days": 60},
    "breadth_timing":       {"min_breadth": 0.5},
    "low_vol_trend":        {"top_k": 10, "vol_days": 126},
    "ibs_reversion":        {"entry_ibs": 0.1},
    "sector_momentum":      {"top_k": 4, "lookback_months": 12},
    "bond_gold_trend":      {"sma_days": 150},
    "xs_momentum":          {"top_k": 10, "lookback_months": 6},
    "dual_momentum":        {"lookback_months": 6},
}
# Round two (docs/strategy_round_two.md): neither beat 60/40 in 2011-2026; both did in 1996-2004. Watched, not proven.
ROUND_TWO_PARAMS = {
    "canary_momentum":       {"top_k": 2},
    "accelerating_momentum": {"safe": "IEF"},
}
LAB_PARAMS = {**WF_PARAMS, **ROUND_TWO_PARAMS}
LIVE_STRATEGIES = STRATEGIES + list(LAB_PARAMS)


# ---------------------------------------------------------------- data

def universe() -> list[str]:
    return sorted(p.stem for p in (REPLAY / "daily").glob("*.parquet"))


def history_panel() -> dict[str, pd.DataFrame]:
    """open/high/low/close/volume as (days x tickers) frames, from the replay's daily cache."""
    cols = {k: {} for k in ("open", "high", "low", "close", "volume")}
    for tk in universe():
        df = pd.read_parquet(REPLAY / "daily" / f"{tk}.parquet").astype("float64")
        df.index = pd.Index(df.index.tz_convert(ET).date)
        df = df[~df.index.duplicated()]
        for k in cols:
            cols[k][tk] = df[k]
    return {k: pd.DataFrame(v).sort_index() for k, v in cols.items()}


def _get(url: str, headers: dict) -> dict:
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                return json.load(r)
        except (urllib.error.HTTPError, OSError) as e:
            code = getattr(e, "code", None)
            if attempt < 5 and (code is None or code in (429, 500, 502, 503, 504)):
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def _headers() -> dict:
    return {"APCA-API-KEY-ID": settings.alpaca_api_key, "APCA-API-SECRET-KEY": settings.alpaca_secret_key}


def wf_tickers() -> list[str]:
    from app.services.backtester import portfolio_strategies as ps
    return sorted(set(ps.ETF_UNIVERSE + ps.STOCKS_2005 + ["SPY"]))


def recent_panel(days: int = 560) -> dict[str, pd.DataFrame]:
    """The last ~385 sessions of adjusted daily bars for the universe plus the walk-forward strategies'
    ETFs and stocks, fetched fresh each run (so a split adjusts the whole window at once). The longest
    look-back is 12 months plus a 200-day average. Ends 20 minutes ago: the free data plan refuses
    newer SIP data."""
    end = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=20)).isoformat()
    start = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days)).isoformat()
    names = sorted(set(universe()) | set(wf_tickers()))
    rows = []
    for i in range(0, len(names), 100):
        token = None
        while True:
            q = dict(symbols=",".join(names[i:i + 100]), timeframe="1Day", start=start, end=end, limit=10_000,
                     adjustment="all", feed="sip", sort="asc")
            if token:
                q["page_token"] = token
            page = _get(f"{settings.alpaca_data_url}/v2/stocks/bars?" + urllib.parse.urlencode(q), _headers())
            for sym, bars in (page.get("bars") or {}).items():
                rows += [(sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]) for b in bars]
            token = page.get("next_page_token")
            if not token:
                break
            time.sleep(0.4)
    df = pd.DataFrame(rows, columns=["ticker", "t", "open", "high", "low", "close", "volume"])
    df["day"] = pd.to_datetime(df.t, utc=True).dt.tz_convert(ET).dt.date
    df = df.drop_duplicates(["ticker", "day"], keep="last")
    return {k: df.pivot(index="day", columns="ticker", values=k).sort_index().astype("float64")
            for k in ("open", "high", "low", "close", "volume")}


def next_session_live(after: date) -> date:
    """The next trading day from Alpaca's market calendar (holidays included)."""
    q = urllib.parse.urlencode({"start": (after + timedelta(days=1)).isoformat(),
                                "end": (after + timedelta(days=10)).isoformat()})
    cal = _get(f"{settings.alpaca_base_url}/v2/calendar?{q}", _headers())
    return date.fromisoformat(cal[0]["date"])


# ---------------------------------------------------------------- strategies

def rebalance_days(sessions: list[date], last_known_next: date | None, kind: str) -> set[date]:
    """Sessions that are the last of their ISO week (kind='week') or month ('month'). The final
    session's successor comes from the market calendar when it isn't in the data yet."""
    nxt = sessions[1:] + ([last_known_next] if last_known_next else [])
    out = set()
    for d, n in zip(sessions, nxt):
        if kind == "week" and n.isocalendar()[:2] != d.isocalendar()[:2]:
            out.add(d)
        if kind == "month" and (n.year, n.month) != (d.year, d.month):
            out.add(d)
    return out


class Signals:
    """Every strategy's target weights for each session close, from data through that close only."""

    def __init__(self, P: dict[str, pd.DataFrame], next_after_last: date | None):
        self.P = P
        self.sessions = list(P["close"].index)
        self.pos = {d: i for i, d in enumerate(self.sessions)}
        close, vol = P["close"], P["volume"]
        # the replay's stocks only: the panel also holds the walk-forward strategies' ETFs (TLT, GLD...)
        own = set(universe())
        stocks = [c for c in close.columns if c in own and c not in ETFS]
        self.stocks = stocks
        self.spy = close["SPY"]
        self.sma200 = self.spy.rolling(200).mean()
        self.ret5 = close[stocks] / close[stocks].shift(5) - 1
        self.mom = close[stocks].shift(21) / close[stocks].shift(252) - 1
        self.price_ok = close[stocks] > 5
        day_ret = close[stocks].pct_change(fill_method=None)
        excess = day_ret.sub(self.spy.pct_change(fill_method=None), axis=0)
        vol_ratio = vol[stocks] / vol[stocks].rolling(20).mean().shift(1)
        self.shock = (excess >= 0.04) & (vol_ratio >= 3) & self.price_ok
        self.shock_size = excess.where(self.shock)
        self.week_ends = rebalance_days(self.sessions, next_after_last, "week")
        self.month_ends = rebalance_days(self.sessions, next_after_last, "month")

    def _last_rebalance(self, d: date, ends: set[date]) -> date | None:
        i = self.pos[d]
        while i >= 0:
            if self.sessions[i] in ends:
                return self.sessions[i]
            i -= 1
        return None

    def _bottom(self, s: pd.Series, n: int) -> list[str]:
        return list(s.dropna().nsmallest(n).index)

    def targets(self, name: str, d: date) -> dict[str, float]:
        if name == "spy_hold":
            return {"SPY": 1.0}
        if name == "spy_trend200":
            ok = np.isfinite(self.sma200.get(d, np.nan)) and self.spy[d] > self.sma200[d]
            return {"SPY": 1.0} if ok else {}
        if name == "weekly_reversal":
            r = self._last_rebalance(d, self.week_ends)
            if r is None:
                return {}
            pick = self._bottom(self.ret5.loc[r].where(self.price_ok.loc[r]), TOP_N)
            return {t: SLOT for t in pick}
        if name == "momentum_12_1":
            r = self._last_rebalance(d, self.month_ends)
            if r is None or self.pos[r] < 252:
                return {}
            pick = list(self.mom.loc[r].where(self.price_ok.loc[r]).dropna().nlargest(TOP_N).index)
            return {t: SLOT for t in pick}
        if name == "shock_drift":
            i = self.pos[d]
            window = self.sessions[max(0, i - HOLD_DRIFT + 1): i + 1]       # events still inside their hold
            ev = self.shock_size.loc[window].stack().dropna()      # pandas 3 keeps NaN in stack()
            if ev.empty:
                return {}
            # newest events first, then the biggest; a stock counts once
            ev = ev.reset_index().set_axis(["day", "ticker", "size"], axis=1)
            ev = ev.sort_values(["day", "size"], ascending=[False, False]).drop_duplicates("ticker")
            return {t: SLOT for t in ev.ticker.head(TOP_N)}
        raise ValueError(name)


def wf_targets(P: dict[str, pd.DataFrame], days: list[date], next_after_last: date) -> dict[tuple[date, str], dict]:
    """Target weights of the walk-forward strategies at each close in `days`.

    The next session is appended as an empty row first: month_end_mask() treats the newest bar as
    a month end (nothing follows it), which would make the monthly strategies rebalance every day.
    With the real next date there, a bar is a month end only when it truly is."""
    from app.services.backtester import portfolio_strategies as ps, round_two
    idx = pd.DatetimeIndex(pd.to_datetime(list(P["close"].index)))
    nxt = pd.Timestamp(next_after_last)
    full = idx.append(pd.DatetimeIndex([nxt])) if nxt > idx[-1] else idx
    panel = {k: P[k].set_axis(idx).reindex(full) for k in ("open", "high", "low", "close", "volume")}
    panel["aux"] = panel["close"][["SPY"]]
    out = {}
    for name, params in LAB_PARAMS.items():
        w = getattr(round_two if name in ROUND_TWO_PARAMS else ps, name)(panel, **params)
        for d in days:
            row = w.loc[pd.Timestamp(d)]
            out[(d, name)] = {t: round(float(v), 6) for t, v in row.items() if np.isfinite(v) and v > 1e-9}
    return out


def day_return(P: dict[str, pd.DataFrame], d: date, prev: date, w_old: dict, w_new: dict) -> tuple[float, float]:
    """Close(prev) -> close(d). w_old is held overnight, then the book moves to w_new at d's open."""
    o, c, pc = P["open"].loc[d], P["close"].loc[d], P["close"].loc[prev]
    def leg(w, a, b):
        return sum(wt * (a[t] / b[t] - 1) for t, wt in w.items() if np.isfinite(a.get(t, np.nan)) and np.isfinite(b.get(t, np.nan)) and b[t] > 0)
    names = set(w_old) | set(w_new)
    turnover = sum(abs(w_new.get(t, 0.0) - w_old.get(t, 0.0)) for t in names)
    return leg(w_old, o, pc) + leg(w_new, c, o) - COST * turnover, turnover


# ---------------------------------------------------------------- backtest

def backtest(sp500_only: bool = False) -> None:
    import strategy_lab as lab
    P = history_panel()
    if sp500_only:      # drop the bot's hand-picked growth names: picked recently, so chosen with hindsight
        from app.services.universe import universe as U
        extra = (set(U.GROWTH_STOCKS) - set(U.get_sp500())) & set(P["close"].columns)
        P = {k: v.drop(columns=sorted(extra)) for k, v in P.items()}
        print(f"S&P 500 names only: dropped {len(extra)} hand-picked growth stocks")
    sig = Signals(P, None)
    sessions = sig.sessions
    start = sessions[260]
    print(f"history {sessions[0]} to {sessions[-1]}, scored from {start}; {len(sig.stocks)} stocks")
    series = {}
    for name in STRATEGIES:
        t0 = time.time()
        rets, w = {}, {}
        for i in range(1, len(sessions)):
            d, prev = sessions[i], sessions[i - 1]
            w[prev] = sig.targets(name, prev)
            if i >= 2:
                rets[d] = day_return(P, d, prev, w[sessions[i - 2]], w[prev])[0]
        s = pd.Series(rets).sort_index()
        series[name] = s[s.index >= start]
        print(f"  {name}: {time.time() - t0:.0f}s")
    spy = series["spy_hold"]
    for name in STRATEGIES:
        lab.show(name, series[name])
        if name != "spy_hold":
            ok, why = ir.passes_gate(series[name], spy)
            print(f"    vs SPY held: {'BEATS' if ok else 'does not beat'} - {'; '.join(why)}")
            lab.report[name]["vs_spy"] = why
    tag = "_sp500" if sp500_only else ""
    out = SHADOW / f"backtest{tag}.json"
    SHADOW.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(lab.report, indent=2, default=str))
    pd.DataFrame(series).to_parquet(SHADOW / f"backtest_returns{tag}.parquet")
    print(f"\nreport saved: {out}")


# ---------------------------------------------------------------- forward record

def db() -> sqlite3.Connection:
    SHADOW.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(LEDGER)
    con.executescript("""
        create table if not exists targets (asof text, strategy text, weights text, decided_at text, late int,
                                            primary key (asof, strategy));
        create table if not exists daily (day text, strategy text, ret real, turnover real, positions int,
                                          primary key (day, strategy));
    """)
    return con


def bot_daily() -> dict[date, float]:
    """The bot's whole paper account, daily % change, from Alpaca's portfolio history."""
    q = urllib.parse.urlencode({"period": "1M", "timeframe": "1D"})
    h = _get(f"{settings.alpaca_base_url}/v2/account/portfolio/history?{q}", _headers())
    from zoneinfo import ZoneInfo
    out = {}
    ts, eq, pl = h.get("timestamp") or [], h.get("equity") or [], h.get("profit_loss") or []
    for i in range(1, len(ts)):
        if eq[i - 1] and pl[i] is not None:      # that day's P&L over the prior close's equity
            out[datetime.fromtimestamp(ts[i], ZoneInfo(ET)).date()] = float(pl[i]) / float(eq[i - 1])
    return out


def run() -> None:
    now_et = pd.Timestamp.now(tz=ET)
    if now_et.hour * 60 + now_et.minute < 16 * 60 + 20 and next_session_live(now_et.date() - timedelta(days=1)) == now_et.date():
        print(f"{now_et:%Y-%m-%d %H:%M} ET: today's session isn't finished; run after 16:20 ET")
        return
    P = recent_panel()
    sessions = list(P["close"].index)
    today = pd.Timestamp.now(tz=ET).date()
    last = sessions[-1]
    if last != today:
        print(f"{today}: no session today (latest bar {last}); recording returns only")
    nxt = next_session_live(last)
    sig = Signals(P, nxt)
    con = db()
    now = datetime.now().isoformat(timespec="seconds")
    have = {(r[0], r[1]): json.loads(r[2]) for r in con.execute("select asof, strategy, weights from targets")}
    first_run = not have

    # 1. decisions for any session close not yet recorded (normally just today's). Past ones are late.
    todo = [last] if first_run else [d for d in sessions if d.isoformat() > max(a for a, _ in have)]
    wf = wf_targets(P, todo, nxt) if todo else {}
    for d in todo:
        for name in LIVE_STRATEGIES:
            w = wf[(d, name)] if name in LAB_PARAMS else sig.targets(name, d)
            con.execute("insert or ignore into targets values (?,?,?,?,?)",
                        (d.isoformat(), name, json.dumps(w), now, int(d != last or last != today)))
            have[(d.isoformat(), name)] = w
    # 2. score each recorded session whose two prior decisions are both in the ledger
    scored = {r[0] for r in con.execute("select distinct day from daily where strategy != 'bot'")}
    for i in range(2, len(sessions)):
        d, prev, prev2 = sessions[i], sessions[i - 1], sessions[i - 2]
        if d.isoformat() in scored:
            continue
        for name in LIVE_STRATEGIES:
            w_new, w_old = have.get((prev.isoformat(), name)), have.get((prev2.isoformat(), name))
            if w_new is None:
                continue
            if w_old is None:
                w_old = {}                      # the first day: start from cash, buy at the open
            r, turn = day_return(P, d, prev, w_old, w_new)
            con.execute("insert or replace into daily values (?,?,?,?,?)", (d.isoformat(), name, r, turn, len(w_new)))
    # 3. the bot's real paper account, same days
    try:
        first = min((a for a, _ in have), default=last.isoformat())
        for d, pct in bot_daily().items():
            if d.isoformat() > first:
                con.execute("insert or replace into daily values (?,?,?,?,?)", (d.isoformat(), "bot", pct, None, None))
    except Exception as e:  # never lose the strategies' record over this
        print(f"bot account history unavailable: {e}")
    con.commit()
    print(f"{now}: decisions for {', '.join(d.isoformat() for d in todo) or 'nothing new'}; next session {nxt}")
    for name in LIVE_STRATEGIES:
        w = have.get((last.isoformat(), name), {})
        print(f"  {name:20s} {len(w):2d} positions  {', '.join(sorted(w)[:8])}{' ...' if len(w) > 8 else ''}")
    report(con)


def report(con: sqlite3.Connection | None = None) -> None:
    con = con or db()
    df = pd.read_sql("select day, strategy, ret from daily", con)
    if df.empty:
        print("no scored days yet: the first decisions are scored after the next session closes")
        return
    wide = df.pivot(index="day", columns="strategy", values="ret").sort_index()
    print(f"\nFORWARD RECORD {wide.index[0]} to {wide.index[-1]} ({len(wide)} sessions)")
    print(f"  {'strategy':20s} {'total':>8s} {'bps/day':>8s} {'best day':>9s} {'worst day':>10s} {'days up':>8s}")
    rows = {}
    for name in LIVE_STRATEGIES + ["bot"]:
        if name not in wide:
            continue
        s = wide[name].dropna()
        total = float((1 + s).prod() - 1)
        rows[name] = dict(days=len(s), total_pct=round(total * 100, 2), mean_bps=round(float(s.mean()) * 1e4, 1),
                          best_pct=round(float(s.max()) * 100, 2), worst_pct=round(float(s.min()) * 100, 2),
                          up=round(float((s > 0).mean()), 2))
        r = rows[name]
        label = "bot (real account)" if name == "bot" else name
        print(f"  {label:20s} {r['total_pct']:+7.2f}%{r['mean_bps']:+8.1f} {r['best_pct']:+8.2f}% {r['worst_pct']:+9.2f}% {r['up']:7.0%}")
    if len(wide) < 60:
        print(f"  ({len(wide)} sessions is far too few to tell skill from luck; judge after 6+ months)")
    (SHADOW / "forward_report.json").write_text(json.dumps(rows, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["backtest", "run", "report"])
    ap.add_argument("--sp500-only", action="store_true", help="backtest without the hand-picked growth stocks")
    args = ap.parse_args()
    if args.mode == "backtest":
        backtest(args.sp500_only)
    else:
        {"run": run, "report": report}[args.mode]()


if __name__ == "__main__":
    main()
