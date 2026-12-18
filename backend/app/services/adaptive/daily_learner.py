"""
Daily self-improvement job.

Runs after the close each trading day and learns from what actually happened:

1. Component weights  — every stored signal carries the score of each algorithm
   (intraday, momentum, mean-reversion, technical, trend lines, news). For each
   (market bias, daily|intraday) group we measure how well each score ranked the
   forward return and shift weight toward the algorithms that predicted well and away
   from those that didn't. The test is a cross-sectional rank-IC taken day by day (so a
   day when the whole market moved teaches nothing), with the days as the samples.
       daily-mode signals    → from the first close after the signal to the next day's close
       intraday-mode signals → from the last finished 5-min bar to that day's close
2. Day-trade parameters — stop distance, reward:risk and minimum intraday score,
   tuned from the day-trade journal (how trades exited, hold times, expectancy).

Guard-rails (it must not be able to wreck itself):
  * needs enough samples across >= MIN_DAYS distinct trading days
  * a weight moves only when its daily IC is clearly non-zero (|t| >= MIN_T over
    >= MIN_IC_DAYS days) and the earlier and later halves of the window agree
  * renormalising never raises a weight whose IC is zero or negative
  * max ±MAX_STEP relative change per component per day
  * every weight stays within [0.5x, 2x] of its hand-set default, then renormalises
  * day-trade params move one 10% step per day inside hard bounds, and drift back to
    their defaults when too few recent trades remain to justify them
  * everything is written to data/training/learned_state.json (versioned in git,
    with a history log) and to the adaptive events feed; reset() restores defaults
  * LEARNING_ENABLED=false turns the whole thing off
"""
import asyncio
import json
import logging
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
MARKET_CLOSE = dtime(16, 0)
SETTLED = dtime(16, 5)      # after this, today's daily bar is final
STATE_PATH = Path(__file__).parents[4] / "data" / "training" / "learned_state.json"

LOOKBACK_DAYS = 30
MIN_SAMPLES   = 60      # per (bias, mode) group, after de-duplication
MIN_DAYS      = 3       # distinct trading days in the sample
MIN_NONZERO   = 0.30    # a component must be non-zero this often to be judged
LEARNING_RATE = 0.15    # max relative change per day = LR (when |IC| >= IC_FULL)
IC_FULL       = 0.15    # |IC| at which the full step is taken
MAX_DRIFT     = (0.5, 2.0)   # bounds relative to the default weight

MIN_CROSS     = 8       # names in one cross-section (day, or day+hour) for its IC to count
MIN_IC_DAYS   = 6       # days with a usable cross-section before a component is judged
MIN_T         = 1.5     # mean daily IC must be this many standard errors from zero

MIN_DAY_TRADES = 15
MIN_SCORED_LONGS = 20   # long trades with an entry intraday score, to judge the score bar
SCORE_STEP = 0.05
DAY_BOUNDS = {"stop_atr": (0.4, 1.2), "reward_risk": (1.2, 3.0), "min_intraday_score": (0.0, 0.5)}
DAY_DEFAULTS = {"stop_atr": 0.6, "reward_risk": 2.0, "min_intraday_score": 0.0}

COMPONENTS = ("intraday", "nlp", "momentum", "mean_reversion", "technical", "trendlines")


# ── State ─────────────────────────────────────────────────────────────────────

def _empty_state() -> dict:
    return {"version": 1, "updated": None, "weights": {}, "day": dict(DAY_DEFAULTS), "history": []}


def load_state() -> dict:
    try:
        if STATE_PATH.exists():
            s = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            s.setdefault("weights", {})
            s.setdefault("history", [])
            s["day"] = {**DAY_DEFAULTS, **s.get("day", {})}
            return s
    except Exception as e:
        logger.warning(f"Could not read learned state: {e}")
    return _empty_state()


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated"] = datetime.now(timezone.utc).isoformat()
    state["history"] = state["history"][-60:]
    STATE_PATH.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8", newline="\n")


_cached: dict = {"mtime": None, "state": None}


def _state_cached() -> dict:
    """Cheap read used on the hot path; reloads only when the file changes."""
    try:
        m = STATE_PATH.stat().st_mtime if STATE_PATH.exists() else None
    except OSError:
        m = None
    if _cached["state"] is None or _cached["mtime"] != m:
        _cached.update(mtime=m, state=load_state())
    return _cached["state"]


def get_learned_weights(bias: str, mode: str) -> dict | None:
    """Learned weights for (bias, 'daily'|'intraday'), or None to use the defaults."""
    return _state_cached().get("weights", {}).get(bias, {}).get(mode)


def get_day_params() -> dict:
    return _state_cached()["day"]


def get_avoid_hours() -> list[int]:
    """Entry hours (ET) the nightly pattern review found to be losing (empty until validated)."""
    return list(_state_cached().get("avoid_hours", []))


def reset() -> None:
    save_state(_empty_state())
    _cached["state"] = None


def set_day_param(key: str, value: float) -> None:
    """Manually set one day-trade parameter (from the Settings page). The nightly learner
    keeps tuning from this new baseline, always inside DAY_BOUNDS."""
    if key not in DAY_BOUNDS:
        raise ValueError(f"unknown day-trade parameter '{key}'")
    lo, hi = DAY_BOUNDS[key]
    state = load_state()
    state["day"][key] = round(float(np.clip(value, lo, hi)), 3)
    save_state(state)
    _cached["state"] = None


# ── Pure learning maths (unit-tested) ─────────────────────────────────────────

def rank_ic(x: pd.Series, y: pd.Series) -> float | None:
    """Spearman rank correlation; None if undefined (constant series, too few points)."""
    df = pd.concat([x, y], axis=1).dropna()
    if len(df) < 20 or df.iloc[:, 0].nunique() < 3 or df.iloc[:, 1].nunique() < 3:
        return None
    ic = df.iloc[:, 0].rank().corr(df.iloc[:, 1].rank())
    return None if pd.isna(ic) else float(ic)


def daily_ic(df: pd.DataFrame, comp: str) -> dict | None:
    """
    Cross-sectional rank IC, measured day by day. Within each slice (one day for daily
    signals, one day+hour for intraday ones) the component's ranking of names is compared
    with their forward returns, so a day when everything rose or fell counts for nothing.
    Slices in a day are averaged, and the days are the independent samples: the t-stat
    and the two halves (earlier days vs later days) come from the per-day ICs.
    Needs columns: comp, 'fwd', 'day', 'slice'. None when fewer than MIN_IC_DAYS days qualify.
    """
    per_day: dict = {}
    for (day, _), g in df.groupby(["day", "slice"]):
        if len(g) < MIN_CROSS or g[comp].nunique() < 3 or g["fwd"].nunique() < 3:
            continue
        ic = g[comp].rank().corr(g["fwd"].rank())
        if pd.notna(ic):
            per_day.setdefault(day, []).append(float(ic))
    days = sorted(per_day)
    if len(days) < MIN_IC_DAYS:
        return None
    v = np.array([np.mean(per_day[d]) for d in days])
    mean, sd = float(v.mean()), float(v.std(ddof=1))
    t = mean / (sd / np.sqrt(len(v))) if sd > 0 else (0.0 if mean == 0 else float(np.sign(mean)) * 99.0)
    h = len(v) // 2
    return {"ic": mean, "t": float(t), "days": len(v),
            "first": float(v[:h].mean()), "second": float(v[h:].mean())}


def evidence_ic(stats: dict | None) -> float | None:
    """The IC to learn from: the mean daily IC when it is clearly non-zero (|t| >= MIN_T) and
    the earlier and later halves of the window agree on its sign; otherwise 0 (hold the
    weight). None when there was nothing to measure."""
    if stats is None:
        return None
    s = np.sign(stats["ic"])
    if abs(stats["t"]) >= MIN_T and s != 0 and np.sign(stats["first"]) == s == np.sign(stats["second"]):
        return stats["ic"]
    return 0.0


def update_weights(current: dict, default: dict, ics: dict) -> dict:
    """
    Move `current` weights one bounded step toward the components with positive IC.
    Components with no usable IC (e.g. a news feed that is always 0) are held fixed —
    never above their default — and only the live components are renormalised to fill
    the remaining weight, so a dead component can't absorb weight from working ones.
    Renormalising never raises a component whose IC is zero or negative: weight freed by
    cuts goes only to the components that predicted well, and with none of those the
    weights are left as they are. Result is bounded relative to `default` and sums to 1.
    """
    fixed, target, step = {}, {}, {}
    for c, w in current.items():
        ic = ics.get(c)
        if ic is None:
            fixed[c] = min(w, default[c])
            continue
        step[c] = LEARNING_RATE * float(np.clip(ic / IC_FULL, -1.0, 1.0))
        lo, hi = default[c] * MAX_DRIFT[0], default[c] * MAX_DRIFT[1]
        target[c] = float(np.clip(w * (1.0 + step[c]), lo, hi))
    winners = [c for c in target if step[c] > 0]
    if not winners:
        s = sum(current.values())
        return {c: round(current[c] / s, 4) for c in current}

    room = max(0.0, 1.0 - sum(fixed.values()))
    scale = room / sum(target.values())
    new = {c: v * scale for c, v in target.items()}
    excess = 0.0
    for c in new:
        if step[c] <= 0 and new[c] > current[c]:
            excess += new[c] - current[c]
            new[c] = current[c]
    wsum = sum(new[c] for c in winners)
    for c in winners:
        new[c] += excess * new[c] / wsum
    out = {**fixed, **new}
    s = sum(out.values())
    return {c: round(out[c] / s, 4) for c in current}


def _toward_defaults(p: dict) -> list[str]:
    """One step of each day-trade parameter back toward its default (in place)."""
    moved = []
    for k, d in DAY_DEFAULTS.items():
        v = p[k]
        if k == "min_intraday_score":
            nv = max(d, v - SCORE_STEP) if v > d else min(d, v + SCORE_STEP)
        else:
            nv = min(d, v * 1.10) if v < d else max(d, v * 0.90)
        nv = round(float(nv), 3)
        if nv != v:
            moved.append(f"{k} {v}->{nv}")
            p[k] = nv
    return moved


def tune_day_params(params: dict, trades: list[dict]) -> tuple[dict, list[str]]:
    """One bounded step on the day-trade parameters from closed journal trades."""
    notes: list[str] = []
    p = dict(params)
    n = len(trades)
    days = len({t["day"] for t in trades if t.get("day")})
    if n < MIN_DAY_TRADES or days < MIN_DAYS:
        notes.append(f"day-trade tuning skipped: {n}/{MIN_DAY_TRADES} closed trades over {days}/{MIN_DAYS} days")
        # The evidence that moved these settings has left the window: drift back to defaults,
        # otherwise a raised score bar that stops the bot trading could never come down.
        moved = _toward_defaults(p)
        if moved:
            notes.append("too few recent trades to back the learned settings -> ease toward defaults: "
                         + ", ".join(moved))
        return p, notes

    def rate(reason):  return sum(1 for t in trades if t["reason"] == reason) / n
    stops = [t for t in trades if t["reason"] == "stop"]
    eods  = [t for t in trades if t["reason"] == "eod"]

    def clip(k, v): return round(float(np.clip(v, *DAY_BOUNDS[k])), 3)

    if rate("stop") > 0.55 and stops and np.mean([t["held"] for t in stops]) < 20:
        p["stop_atr"] = clip("stop_atr", p["stop_atr"] * 1.10)
        notes.append(f"stops {rate('stop'):.0%} of exits and hit within ~{np.mean([t['held'] for t in stops]):.0f}m "
                     f"-> widen stop to {p['stop_atr']} ATR")
    if rate("take_profit") < 0.15 and eods and np.mean([t["pnl_pct"] for t in eods]) > 0:
        p["reward_risk"] = clip("reward_risk", p["reward_risk"] * 0.90)
        notes.append(f"targets hit only {rate('take_profit'):.0%} while EOD exits are profitable "
                     f"-> reward:risk {p['reward_risk']}")
    elif rate("take_profit") > 0.50:
        p["reward_risk"] = clip("reward_risk", p["reward_risk"] * 1.10)
        notes.append(f"targets hit {rate('take_profit'):.0%} -> stretch reward:risk to {p['reward_risk']}")
    # The intraday-score bar gates long day trades only. Judge it by whether the long trades
    # nearest the bar (the lower-scored half) did worse than the higher-scored half.
    longs = sorted((t for t in trades if t.get("score") is not None and t.get("side", "long") == "long"),
                   key=lambda t: t["score"])
    bar, default_bar = p["min_intraday_score"], DAY_DEFAULTS["min_intraday_score"]
    if len(longs) >= MIN_SCORED_LONGS:
        h = len(longs) // 2
        low = float(np.mean([t["pnl"] for t in longs[:h]]))
        high = float(np.mean([t["pnl"] for t in longs[h:]]))
        split = (f"lower-scored longs avg ${low:,.0f}, higher-scored ${high:,.0f} "
                 f"(split at score {longs[h]['score']:.2f})")
        if low < 0 and low < high:
            p["min_intraday_score"] = clip("min_intraday_score", bar + SCORE_STEP)
            if p["min_intraday_score"] != bar:
                notes.append(f"{split} -> require intraday score >= {p['min_intraday_score']}")
        elif bar > default_bar and (low > 0 or low >= high):
            p["min_intraday_score"] = clip("min_intraday_score", max(default_bar, bar - SCORE_STEP))
            notes.append(f"{split} -> the bar isn't filtering out losers; lower it to "
                         f"{p['min_intraday_score']}")
    elif bar > default_bar:
        p["min_intraday_score"] = clip("min_intraday_score", max(default_bar, bar - SCORE_STEP))
        notes.append(f"only {len(longs)}/{MIN_SCORED_LONGS} long trades with an entry score -> "
                     f"ease intraday score bar to {p['min_intraday_score']}")
    return p, notes or ["day-trade parameters unchanged"]


# ── Data: forward returns for stored signals ──────────────────────────────────

def _flatten(df: pd.DataFrame) -> pd.DataFrame:
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [str(c[0]).lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    return df


def _forward_returns(rows: list[dict]) -> pd.DataFrame:
    """Blocking. Adds a 'fwd' column (forward return) to each signal row; drops those without."""
    import yfinance as yf

    out = []
    by_ticker: dict[str, list[dict]] = {}
    for r in rows:
        by_ticker.setdefault(r["ticker"], []).append(r)
    now_et = datetime.now(ET)

    for ticker, sigs in by_ticker.items():
        try:
            daily = _flatten(yf.download(ticker, period="3mo", interval="1d", progress=False, auto_adjust=True))
            intra = None
            if any(s["mode"] == "intraday" for s in sigs):
                intra = _flatten(yf.download(ticker, period="1mo", interval="5m", progress=False, auto_adjust=True))
                if not intra.empty:
                    intra.index = (intra.index.tz_localize("UTC") if intra.index.tz is None else intra.index).tz_convert(ET)
            if daily.empty:
                continue
            daily.index = pd.to_datetime(daily.index).tz_localize(None)
            closes = daily["close"]
        except Exception as e:
            logger.debug(f"forward-return fetch failed for {ticker}: {e}")
            continue

        for s in sigs:
            fwd, day = _forward_return(s, intra, closes, now_et)
            if fwd is not None:
                out.append({**s, "fwd": fwd, "day": day})
    return pd.DataFrame(out)


BAR = pd.Timedelta(minutes=5)


def _forward_return(s: dict, intra: pd.DataFrame | None, closes: pd.Series,
                    now_et: datetime) -> tuple[float | None, str | None]:
    """(forward return, entry day) for one signal, using only prices after the signal.
    intraday: from the close of the last 5-min bar finished by the signal to that day's close.
    daily: from the first daily close at or after the signal to the next trading day's close
    (a signal during the session enters at that day's close, one after the close at the next)."""
    t = s["time"].astimezone(ET)
    if s["mode"] == "intraday":
        if intra is None or intra.empty:
            return None, None
        day = intra[intra.index.date == t.date()]
        complete = t.date() < now_et.date() or now_et.time() > SETTLED
        done = day[day.index + BAR <= t]            # yfinance labels a bar by its start
        if not (complete and len(done)):
            return None, None
        entry, exit_ = float(done["close"].iloc[-1]), float(day["close"].iloc[-1])
        return (exit_ / entry - 1 if entry > 0 else None), t.date().isoformat()
    first = pd.Timestamp(t.date()) + (pd.Timedelta(days=1) if t.time() >= MARKET_CLOSE else pd.Timedelta(0))
    later = closes[closes.index >= first]
    if len(later) < 2:
        return None, None
    if not (later.index[1].date() < now_et.date() or now_et.time() > SETTLED):
        return None, None
    entry, exit_ = float(later.iloc[0]), float(later.iloc[1])
    return (exit_ / entry - 1 if entry > 0 else None), later.index[0].date().isoformat()


async def _load_signals() -> list[dict]:
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.models.signal import Signal

    cutoff = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    async with AsyncSessionLocal() as db:
        sigs = (await db.execute(select(Signal).where(Signal.created_at >= cutoff))).scalars().all()

    rows = []
    for s in sigs:
        q = (s.raw_headlines or {}).get("_quant") if isinstance(s.raw_headlines, dict) else None
        if not q or "bias" not in q or "mode" not in q:
            continue                       # signals from before bias tracking carry no usable label
        t = s.created_at if s.created_at.tzinfo else s.created_at.replace(tzinfo=timezone.utc)
        rows.append({
            "ticker": s.ticker, "time": t, "bias": q["bias"], "mode": q["mode"],
            **{c: float(q.get(c, 0.0) or 0.0) for c in COMPONENTS},
        })
    return rows


def _dedupe(df: pd.DataFrame) -> pd.DataFrame:
    """Signals every 5 minutes are near-duplicates of one outcome. Keep one per ticker per
    'slice': per entry day for daily signals (they all share the same close-to-close return)
    and per hour for intraday ones. 'slice' is also the cross-section daily_ic ranks within."""
    df = df.copy()
    hour = df["time"].apply(lambda t: t.astimezone(ET).strftime("%H"))
    df["slice"] = np.where(df["mode"] == "intraday", df["day"] + " " + hour, df["day"])
    return df.sort_values("time").groupby(["ticker", "slice", "mode"], as_index=False).last()


# ── Orchestration ─────────────────────────────────────────────────────────────

async def _learn_weights(state: dict, report: list[str]) -> None:
    from app.services.strategy.market_bias import PROFILES

    rows = await _load_signals()
    if not rows:
        report.append("weights: no labelled signals yet (signals since bias tracking began are needed)")
        return
    df = await asyncio.to_thread(_forward_returns, rows)
    if df.empty:
        report.append("weights: no signals old enough to have a forward return yet")
        return
    df = _dedupe(df)

    for bias in ("bull", "neutral", "bear"):
        for mode in ("daily", "intraday"):
            g = df[(df["bias"] == bias) & (df["mode"] == mode)]
            tag = f"{bias}/{mode}"
            days = g["day"].nunique() if len(g) else 0
            if len(g) < MIN_SAMPLES or days < MIN_DAYS:
                report.append(f"weights {tag}: {len(g)} samples over {days}d (need {MIN_SAMPLES} over {MIN_DAYS}d) - unchanged")
                continue
            profile = PROFILES[bias]
            default = profile.intraday_weights if mode == "intraday" else profile.daily_weights
            current = state["weights"].get(bias, {}).get(mode, default)
            stats, ics = {}, {}
            for c in default:
                if c == "llm" or c not in g:
                    continue
                if (g[c] != 0).mean() < MIN_NONZERO:
                    continue
                st = daily_ic(g, c)
                if st is not None:
                    stats[c], ics[c] = st, evidence_ic(st)
            new = update_weights(current, default, ics)
            state["weights"].setdefault(bias, {})[mode] = new
            measured = ", ".join(f"{c} IC {st['ic']:+.3f} t={st['t']:+.1f}"
                                 f"{'' if ics[c] else ' (not significant/consistent)'}"
                                 for c, st in stats.items())
            moved = ", ".join(f"{c} {current[c]:.2f}->{new[c]:.2f}"
                              for c in new if abs(new[c] - current[c]) >= 0.005)
            report.append(f"weights {tag}: n={len(g)} over {days}d - {measured or 'nothing measurable'}"
                          f" - {moved or 'no meaningful change'}")


async def _learn_day_params(state: dict, report: list[str]) -> None:
    from sqlalchemy import select
    from app.db.session import AsyncSessionLocal
    from app.models.day_trade import DayTrade

    cutoff = datetime.now(timezone.utc) - timedelta(days=LOOKBACK_DAYS)
    async with AsyncSessionLocal() as db:
        rows = (await db.execute(
            select(DayTrade).where(DayTrade.status == "closed", DayTrade.entry_time >= cutoff)
        )).scalars().all()
    def _day(r):
        t = r.entry_time if r.entry_time.tzinfo else r.entry_time.replace(tzinfo=timezone.utc)
        return t.astimezone(ET).date().isoformat()

    def _score(r):
        v = (r.features or {}).get("intraday") if isinstance(r.features, dict) else None
        return None if v is None else float(v) * (-1.0 if r.side == "short" else 1.0)

    trades = [{"reason": r.exit_reason, "pnl": r.pnl or 0.0, "pnl_pct": r.pnl_pct or 0.0,
               "held": r.held_minutes or 0, "day": _day(r), "side": r.side or "long",
               "score": _score(r)} for r in rows if r.pnl is not None]
    state["day"], notes = tune_day_params(state["day"], trades)
    report.extend(notes)

    from app.services.adaptive import patterns
    today = datetime.now(ET).date().isoformat()
    report.extend(patterns.post_mortem([
        {"ticker": r.ticker, "pnl": r.pnl, "entry_price": r.entry_price, "stop_price": r.stop_price,
         "held": r.held_minutes or 0, "score": r.quant_score}
        for r in rows if r.exit_reason == "stop" and r.pnl is not None and _day(r) == today]))
    report_p = patterns.analyze(patterns.trade_dicts(rows))
    hours = patterns.avoid_hours(report_p)
    if hours != state.get("avoid_hours", []):
        report.append(f"pattern review: avoid entry hours {hours or 'none'} "
                      f"(was {state.get('avoid_hours', []) or 'none'}; {report_p['n']} trades)")
    state["avoid_hours"] = hours


async def run_daily_learning(dry_run: bool = False) -> dict:
    """Entry point (scheduler + API). Returns the report; persists unless dry_run."""
    from app.config import settings
    if not settings.learning_enabled:
        return {"status": "disabled", "report": ["learning disabled (LEARNING_ENABLED=false)"]}

    state = load_state()
    report: list[str] = []
    try:
        await _learn_weights(state, report)
    except Exception as e:
        logger.exception("weight learning failed")
        report.append(f"weights: error {e!r}")
    try:
        await _learn_day_params(state, report)
    except Exception as e:
        logger.exception("day-param learning failed")
        report.append(f"day params: error {e!r}")

    state["history"].append({"date": datetime.now(ET).date().isoformat(), "report": report})
    if not dry_run:
        save_state(state)
        _cached["state"] = None
        try:
            from app.db.session import AsyncSessionLocal
            from app.models.adaptive import AdaptiveEvent
            async with AsyncSessionLocal() as db:
                db.add(AdaptiveEvent(event_type="daily_learning",
                                     description="Daily learning: " + "; ".join(report)[:480],
                                     data={"report": report, "day": state["day"]}))
                await db.commit()
        except Exception as e:
            logger.warning(f"Could not log learning event: {e}")
    for line in report:
        logger.info(f"[LEARN] {line}")
    return {"status": "ok", "dry_run": dry_run, "report": report, "day": state["day"],
            "weights": state["weights"]}
