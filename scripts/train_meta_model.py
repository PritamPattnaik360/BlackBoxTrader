"""
"Should I take this trade?" — a meta-model on top of the bot's own day-trade rule.

The bot's rule picks trades; this model learns which of those picks tend to work, from the
replayed outcome of every pick (the bot's 0.6 ATR stop and 1.2R target, costs included).
Inputs are what the bot knows at entry: each component score, the blended score and how far it
cleared the buy bar, RVOL, VWAP/ORB reads, time of day, the stock's ATR%, SPY's move so far
today, and the market bias.

Change control (intraday_replay): the model and its cut-off are chosen on DEVELOPMENT days only
(train 2022-23, pick the cut-off on 2024, refit on 2022-24), then judged once on HOLDOUT through
passes_gate against the unfiltered rule. It is saved only if it passes, unless --save-anyway.

    cd backend; python ../scripts/train_meta_model.py
"""
import argparse
import json
import pickle
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import replay_eval as rv  # noqa: E402
from app.services.backtester import intraday_replay as ir  # noqa: E402

MODEL_PATH = ROOT / "data" / "models" / "meta_model.joblib"
FEATURES = ["intraday", "vwap", "orb", "imom", "fade", "rvol", "momentum", "mean_reversion", "technical",
            "trendlines", "score", "over_bar", "minute", "atr_pct", "spy_day", "bias_bull", "bias_bear", "pick"]
CUTOFFS = np.round(np.arange(0.30, 0.66, 0.025), 3)
TUNE_YEAR = 2024


def candidates(scans: pd.DataFrame, bars: "rv.Bars") -> pd.DataFrame:
    """Every pick the LOOSE day-trade rule makes, with its features and replayed outcome."""
    gates = (scans.intraday >= 0.35) & (scans.score >= 0.30) & (scans.vwap >= 0.35) & (scans.spy_day > rv.RISK_OFF)
    trades = rv.replay(scans[gates], bars, "long", 0.6, 1.2)
    rows = scans[gates].merge(trades[["day", "minute", "ticker", "ret", "reason"]], on=["day", "minute", "ticker"])
    entry = np.array([bars.session(t, d)[0][int(k)] for t, d, k in zip(rows.ticker, rows.day, rows.entry_bar)])
    rows["atr_pct"] = rows["atr"] / entry
    rows["over_bar"] = rows["score"] - rows["buy_thr"]
    rows["bias_bull"] = (rows["bias"] == "bull").astype(float)
    rows["bias_bear"] = (rows["bias"] == "bear").astype(float)
    rows["pick"] = (rows["pick"].astype(str) == "day").astype(float)     # on the day list, not swing
    rows["year"] = [d.year for d in rows.day]
    return rows


def fit(rows: pd.DataFrame):
    from sklearn.ensemble import HistGradientBoostingClassifier
    m = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=200, min_samples_leaf=200,
                                       l2_regularization=1.0, random_state=0)
    m.fit(rows[FEATURES].to_numpy(float), (rows["ret"] > 0).astype(int))
    return m


def series_for(rows: pd.DataFrame, keep: np.ndarray, sessions: list) -> pd.Series:
    return rv.account_series(rows.loc[keep, ["day", "minute", "ticker", "ret"]], sessions)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save-anyway", action="store_true")
    args = ap.parse_args()

    plan = pickle.load(open(rv.PANEL / "plan.pkl", "rb"))
    sessions = sorted(plan)
    scans = rv.add_scores(rv.load_panel("scans"))
    spy = rv.spy_tables()
    prev = pd.Series({d: p["spy_prev_close"] for d, p in plan.items()})
    scans["spy_day"] = spy.reindex(pd.MultiIndex.from_arrays([scans.day, scans.minute])).values \
        / prev.reindex(scans.day).values - 1
    rows = candidates(scans, rv.Bars()).dropna(subset=FEATURES + ["ret"]).reset_index(drop=True)
    in_dev = ir.in_period(pd.Index(rows.day), ir.DEVELOPMENT)
    in_hold = ir.in_period(pd.Index(rows.day), ir.HOLDOUT)
    print(f"{len(rows):,} replayed picks: {in_dev.sum():,} development, {in_hold.sum():,} holdout; "
          f"{(rows.ret > 0).mean():.0%} win", flush=True)

    # 1. pick the cut-off on 2024 with a model that never saw 2024
    early = rows[in_dev & (rows.year < TUNE_YEAR)]
    tune = rows[rows.year == TUNE_YEAR]
    p_tune = fit(early).predict_proba(tune[FEATURES].to_numpy(float))[:, 1]
    tune_sessions = [d for d in sessions if d.year == TUNE_YEAR]
    base = series_for(tune, np.ones(len(tune), bool), tune_sessions)
    table = []
    for c in CUTOFFS:
        s = series_for(tune, p_tune >= c, tune_sessions)
        st, diff = ir.daily_stats(s), ir.daily_stats(s - base)
        table.append({"cutoff": float(c), "kept": float((p_tune >= c).mean()), "mean_bps": st["mean_bps"],
                      "t": st["t"], "vs_rule_bps": diff["mean_bps"], "vs_rule_t": diff["t"]})
        print(f"  2024 cut-off {c:.3f}: keeps {table[-1]['kept']:.0%}, {st['mean_bps']} bps/day "
              f"(t {st['t']}), vs rule {diff['mean_bps']} bps/day (t {diff['t']})", flush=True)
    best = max((r for r in table if r["kept"] >= 0.2 and r["vs_rule_t"] is not None),
               key=lambda r: r["vs_rule_t"], default=None)
    if best is None:
        print("no usable cut-off on 2024", flush=True)
        return
    cutoff = best["cutoff"]
    print(f"chosen cut-off {cutoff} (from 2024 only)", flush=True)

    # 2. refit on all development days and judge once on holdout
    model = fit(rows[in_dev])
    hold = rows[in_hold]
    p = model.predict_proba(hold[FEATURES].to_numpy(float))[:, 1]
    rule = series_for(hold, np.ones(len(hold), bool), sessions)
    meta = series_for(hold, p >= cutoff, sessions)
    print(f"\nHOLDOUT: keeps {(p >= cutoff).mean():.0%} of {len(hold):,} picks", flush=True)
    for label, s in (("rule alone", rule), ("rule + meta-model", meta)):
        print(f"  {label:18s} {rv.fmt(ir.daily_stats(s[ir.in_period(s.index, ir.HOLDOUT)]))}")
        print(f"    by year: {ir.yearly_means(s[ir.in_period(s.index, ir.HOLDOUT)])}")
    ok, why = ir.passes_gate(meta, rule)
    print(f"  GATE: {'PASS' if ok else 'FAIL'} - {'; '.join(why)}", flush=True)
    from sklearn.inspection import permutation_importance
    imp = permutation_importance(model, hold[FEATURES].to_numpy(float), (hold["ret"] > 0).astype(int),
                                 n_repeats=3, random_state=0, scoring="roc_auc")
    ranked = sorted(zip(FEATURES, imp.importances_mean), key=lambda kv: -kv[1])
    print("  what it leans on (holdout AUC drop when shuffled): "
          + ", ".join(f"{k} {v:+.3f}" for k, v in ranked[:8]))

    result = {"cutoff": cutoff, "tune_2024": table, "holdout_kept": float((p >= cutoff).mean()),
              "gate": ok, "why": why, "importance": dict(ranked)}
    (rv.BASE / "meta_report.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    if ok or args.save_anyway:
        import joblib
        MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"model": model, "features": FEATURES, "cutoff": cutoff, "info": result,
                     "trained": date.today().isoformat()}, MODEL_PATH, compress=3)
        print(f"saved {MODEL_PATH}", flush=True)


if __name__ == "__main__":
    main()
