"""Filter report: flagged vs unflagged trades per filter, and when to suggest enforce."""
from types import SimpleNamespace as NS

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.filters import report as rp


def _t(pnl, flagged=(), ran=("event", "red_flag")):
    return rp.Trade("X", pnl, {n: f"{n} reason" for n in flagged}, tuple(ran))


def test_stats_split_and_not_enough_data():
    trades = [_t(-50, ["event"]), _t(30), _t(20), _t(-10, ["event", "red_flag"])]
    rows = {r["filter"]: r for r in rp.build(trades)}
    ev = rows["event"]
    assert ev["ran_on"] == 4
    assert ev["flagged"] == {"count": 2, "wins": 0, "win_rate": 0.0, "total_pnl": -60.0, "avg_pnl": -30.0}
    assert ev["unflagged"]["count"] == 2 and ev["unflagged"]["total_pnl"] == 50.0
    assert ev["suggestion"] == "keep logging" and "2 flagged trades so far" in ev["why"]
    assert rows["red_flag"]["flagged"]["count"] == 1


def test_enforce_when_flagged_trades_lose():
    trades = [_t(-20, ["event"]) for _ in range(15)] + [_t(10, ["event"]) for _ in range(5)] + [_t(15) for _ in range(30)]
    ev = {r["filter"]: r for r in rp.build(trades)}["event"]
    assert ev["flagged"]["count"] == 20 and ev["flagged"]["total_pnl"] == -250.0
    assert ev["suggestion"] == "enforce" and "-250.00" in ev["why"]
    assert len(ev["examples"]) == 5


def test_keep_in_log_when_flagged_trades_made_money():
    trades = [_t(10, ["event"]) for _ in range(25)] + [_t(-5) for _ in range(10)]
    ev = {r["filter"]: r for r in rp.build(trades)}["event"]
    assert ev["suggestion"] == "keep in log mode"


def test_losing_but_no_worse_than_unflagged_is_not_enforced():
    trades = [_t(-5, ["event"]) for _ in range(20)] + [_t(-10) for _ in range(20)]
    assert {r["filter"]: r for r in rp.build(trades)}["event"]["suggestion"] == "keep in log mode"


def test_from_rows_skips_open_and_pre_filter_trades():
    rows = [NS(ticker="A", status="closed", pnl=5.0, features={"filters": {}, "filters_ran": ["event"]}),
            NS(ticker="B", status="open", pnl=None, features={"filters": {}, "filters_ran": ["event"]}),
            NS(ticker="C", status="closed", pnl=-3.0, features={"vwap_score": 0.5}),   # before the filters existed
            NS(ticker="D", status="closed", pnl=-3.0, features=None)]
    got = rp.from_rows(rows)
    assert [t.ticker for t in got] == ["A"]


def test_endpoint_is_not_taken_by_the_ticker_route(monkeypatch):
    from app.api.v1 import news

    async def fake_load():
        return [{"filter": "event"}]
    monkeypatch.setattr(rp, "load_report", fake_load)
    app = FastAPI()
    app.include_router(news.router)
    d = TestClient(app).get("/news/filter-report").json()
    assert d["filters"] == [{"filter": "event"}] and d["min_flagged"] == rp.MIN_FLAGGED
