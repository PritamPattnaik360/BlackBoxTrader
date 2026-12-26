import json
import sqlite3

import pytest

from app.services import progress as p


def test_stats_empty():
    s = p._stats([])
    assert s["days"] == 0 and s["total_pct"] is None and s["started"] is None


def test_stats_compounds_and_finds_drawdown():
    rets = [("2026-01-02", 0.10), ("2026-01-05", -0.20), ("2026-01-06", 0.05)]
    s = p._stats(rets)
    assert s["days"] == 3
    assert s["total_pct"] == pytest.approx((1.1 * 0.8 * 1.05 - 1) * 100, abs=0.01)
    assert s["max_dd_pct"] == pytest.approx(-20.0, abs=0.01)       # from the 1.10 peak to 0.88
    assert s["last_pct"] == 5.0 and s["best_pct"] == 10.0 and s["worst_pct"] == -20.0
    assert s["up_pct"] == 67
    assert s["sharpe"] is None                                      # too short to mean anything
    assert (s["started"], s["last_day"]) == ("2026-01-02", "2026-01-06")


def test_stats_reports_sharpe_after_three_months():
    rets = [(f"d{i:03d}", 0.001 if i % 2 else -0.0005) for i in range(70)]
    assert p._stats(rets)["sharpe"] is not None


def _ledger(path):
    con = sqlite3.connect(path)
    con.executescript("""
        create table targets (asof text, strategy text, weights text, decided_at text, late int, primary key (asof, strategy));
        create table daily (day text, strategy text, ret real, turnover real, positions int, primary key (day, strategy));
    """)
    con.execute("insert into targets values ('2026-12-21','spy_hold',?, 'x', 0)", (json.dumps({"SPY": 1.0}),))
    con.execute("insert into targets values ('2026-12-22','spy_hold',?, 'x', 0)", (json.dumps({"SPY": 1.0}),))
    con.execute("insert into targets values ('2026-12-22','weekly_reversal',?, 'x', 0)", (json.dumps({"AAA": 0.05, "BBB": 0.05}),))
    con.execute("insert into daily values ('2026-12-22','spy_hold',0.01,1,1)")
    con.execute("insert into daily values ('2026-12-23','spy_hold',-0.005,0,1)")
    con.execute("insert into daily values ('2026-12-23','bot',0.002,null,null)")
    con.commit()
    con.close()


def test_shadow_lists_every_strategy_even_before_its_first_decision(tmp_path, monkeypatch):
    db = tmp_path / "shadow.db"
    _ledger(db)
    monkeypatch.setattr(p, "SHADOW_DB", db)
    monkeypatch.setattr(p, "SHADOW_BACKTEST", tmp_path / "missing.json")
    methods, series = p._shadow()
    by = {m["id"]: m for m in methods}
    assert set(p.SHADOW_INFO) <= set(by)                            # all 18, scored or not
    spy = by["spy_hold"]
    assert spy["status"] == "shadow" and spy["days"] == 2 and spy["holdings_asof"] == "2026-12-22"
    assert spy["recording_since"] == "2026-12-21"
    assert spy["total_pct"] == pytest.approx((1.01 * 0.995 - 1) * 100, abs=0.01)
    wr = by["weekly_reversal"]
    assert wr["days"] == 0 and wr["n_holdings"] == 2 and wr["invested_pct"] == 10.0
    assert "scored after" in wr["status_note"]
    vt = by["vol_target"]                                           # added Dec 25, no decision yet
    assert vt["status"] == "starting" and vt["holdings"] == [] and vt["holdings_asof"] is None
    assert vt["expected"]["source"].startswith("Walk-forward")
    assert "bot" not in by                                          # the ledger's bot row is not a strategy
