"""Entry-filter framework: off / log / enforce, failures never block, results reach the journal."""
import asyncio

import pytest

from app.config import settings
from app.services import filters, runtime_settings as rs
from app.services.filters import base
from app.services.trading_engine import executor, loss_guard
from tests.unit.test_exits_and_shorts import MORNING, _signal, fake_broker, swing_ready  # noqa: F401


@pytest.fixture
def fake_filters(monkeypatch):
    """Two filters: 'alpha' always flags, 'beta' never does. Both default to log mode."""
    calls = []

    def alpha(ctx):
        calls.append(("alpha", ctx.ticker, ctx.side))
        return f"alpha dislikes {ctx.ticker}"

    def beta(ctx):
        calls.append(("beta", ctx.ticker, ctx.side))
        return None

    monkeypatch.setitem(base._REGISTRY, "alpha", alpha)
    monkeypatch.setitem(base._REGISTRY, "beta", beta)
    modes.update(alpha="log", beta="log")
    monkeypatch.setattr(base, "_configured_mode", lambda name: modes.get(name, "off"))
    return calls


modes: dict[str, str] = {}   # test-set filter modes (the real ones live on settings)


def _ctx(ticker="X", side="long"):
    return filters.EntryContext(ticker, side, MORNING, {})


def test_log_mode_records_but_does_not_block(fake_filters):
    hits, ran = filters.evaluate(_ctx())
    assert [(v.name, v.mode) for v in hits] == [("alpha", "log")]
    assert ran == ["alpha", "beta"]
    assert filters.first_enforced(hits) is None
    assert filters.as_features(hits, ran) == {"filters": {"alpha": "alpha dislikes X"}, "filters_ran": ["alpha", "beta"]}


def test_enforce_mode_blocks(fake_filters, monkeypatch):
    modes["alpha"] = "enforce"
    hits, _ = filters.evaluate(_ctx())
    assert filters.first_enforced(hits).name == "alpha"


def test_off_mode_is_not_evaluated(fake_filters, monkeypatch):
    modes["alpha"] = "off"
    hits, ran = filters.evaluate(_ctx())
    assert hits == [] and ran == ["beta"] and all(c[0] != "alpha" for c in fake_filters)


def test_unknown_or_missing_mode_counts_as_off(fake_filters, monkeypatch):
    modes["alpha"] = "sometimes"
    assert filters.mode("alpha") == "off" and filters.mode("never_defined") == "off"


def test_a_failing_filter_never_blocks(fake_filters, monkeypatch):
    def broken(ctx):
        raise RuntimeError("news feed down")
    monkeypatch.setitem(base._REGISTRY, "alpha", broken)
    modes["alpha"] = "enforce"
    hits, ran = filters.evaluate(_ctx())
    assert hits == [] and ran == ["beta"]


# ── Executor integration ──────────────────────────────────────────────────────

@pytest.fixture
def day_entry_ready(fake_broker, swing_ready, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "day_trade_min_score", 0.30)
    monkeypatch.setattr(settings, "day_trade_min_vwap", 0.35)
    monkeypatch.setattr(executor, "_pattern_block_reason", lambda now: None)

    async def no_stops():
        return []
    monkeypatch.setattr(loss_guard, "recent_stops", no_stops)
    return fake_broker


def _day_buy():
    return asyncio.run(executor.execute_signal(_signal("BUY", "NVDA"), 0, 100_000, style="day",
                                               quant_score=0.5, vwap_score=0.5))


def test_log_mode_trade_goes_ahead_and_journal_keeps_the_flag(day_entry_ready, fake_filters):
    calls, _ = day_entry_ready
    res = _day_buy()
    assert res["action"] == "submitted" and len(calls["bracket"]) == 1
    features = calls["journal"][0][1]["features"]
    assert features["filters"] == {"alpha": "alpha dislikes NVDA"}
    assert features["filters_ran"] == ["alpha", "beta"]
    assert ("alpha", "NVDA", "long") in fake_filters


def test_enforce_mode_skips_the_trade(day_entry_ready, fake_filters, monkeypatch):
    calls, _ = day_entry_ready
    modes["alpha"] = "enforce"
    res = _day_buy()
    assert res["action"] == "skip" and res["reason"] == "alpha filter: alpha dislikes NVDA"
    assert calls["bracket"] == [] and calls["oto"] == [] and calls["journal"] == []


def test_exits_are_never_filtered(fake_broker, fake_filters, monkeypatch):  # noqa: F811
    calls, state = fake_broker
    modes["alpha"] = "enforce"
    state["positions"] = [{"ticker": "NVDA", "contract_symbol": None, "option_type": None, "qty": 5.0,
                           "avg_entry_price": 90.0, "current_price": 100.0}]
    res = asyncio.run(executor.execute_signal(_signal("SELL", "NVDA"), 0, 100_000))
    assert res["action"] == "submitted" and calls["flatten"] == ["NVDA"] and fake_filters == []


# ── The Settings page's choice type ───────────────────────────────────────────

def test_choice_setting_validation(monkeypatch):
    monkeypatch.setitem(rs.FIELDS, "alpha_filter_mode", rs._filter_mode_field("Alpha", "Test filter."))
    assert rs.coerce("alpha_filter_mode", "ENFORCE") == "enforce"
    assert rs.coerce("alpha_filter_mode", " log ") == "log"
    with pytest.raises(ValueError, match="one of"):
        rs.coerce("alpha_filter_mode", "sometimes")
