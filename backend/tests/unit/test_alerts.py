"""Email alerts: settings gate, repeat suppression, daily cap, SMTP modes (fake server), the held-stock
red-flag check, the daily summary text and the journal hooks."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from app.config import settings
from app.services.alerts import notifier, watch

T0 = 1_800_000_000.0


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.ssl = host, port, context is not None
        self.calls, self.sent = [], []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user))

    def send_message(self, msg):
        self.sent.append(msg)


class SyncThread:
    def __init__(self, target, args=(), **kw):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(notifier.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(notifier.threading, "Thread", SyncThread)
    for k, v in dict(alert_email_enabled=True, smtp_host="smtp.test", smtp_port=587, smtp_user="bot@test.com",
                     smtp_password="pw", alert_email_to="me@test.com, other@test.com").items():
        monkeypatch.setattr(settings, k, v)
    monkeypatch.setattr(notifier, "_last_sent", {})
    monkeypatch.setattr(notifier, "_day", None)
    monkeypatch.setattr(notifier, "_count", 0)
    clock = [T0]
    monkeypatch.setattr(notifier.time, "time", lambda: clock[0])
    return clock


def _sent():
    return [m for s in FakeSMTP.instances for m in s.sent]


def test_off_or_unconfigured_sends_nothing(smtp, monkeypatch):
    monkeypatch.setattr(settings, "alert_email_enabled", False)
    assert notifier.notify("x", "y") is False
    monkeypatch.setattr(settings, "alert_email_enabled", True)
    monkeypatch.setattr(settings, "alert_email_to", "")
    assert notifier.notify("x", "y") is False
    assert _sent() == []


def test_sends_with_starttls_and_login(smtp):
    assert notifier.notify("Opened long AAPL", "body text")
    s = FakeSMTP.instances[0]
    assert (s.host, s.port) == ("smtp.test", 587) and s.calls == ["starttls", ("login", "bot@test.com")]
    m = s.sent[0]
    assert m["Subject"] == "[BlackBoxTrader] Opened long AAPL"
    assert m["To"] == "me@test.com, other@test.com" and m["From"] == "bot@test.com"
    assert m.get_content().strip() == "body text"


def test_port_465_uses_ssl(smtp, monkeypatch):
    monkeypatch.setattr(settings, "smtp_port", 465)
    notifier.notify("x", "y")
    s = FakeSMTP.instances[0]
    assert s.ssl and "starttls" not in s.calls


def test_repeat_suppressed_for_30_minutes(smtp):
    assert notifier.notify("Shock", "a", key="news_shock")
    smtp[0] += 29 * 60
    assert not notifier.notify("Shock", "b", key="news_shock")
    assert notifier.notify("Other", "c", key="other")
    smtp[0] += 2 * 60
    assert notifier.notify("Shock", "d", key="news_shock")
    assert len(_sent()) == 3


def test_daily_cap_and_force(smtp):
    for i in range(notifier.DAILY_CAP):
        assert notifier.notify(f"a{i}", "x")
    assert not notifier.notify("one too many", "x")
    assert notifier.notify("Day summary", "x", force=True)          # summary still goes
    smtp[0] += 24 * 3600                                             # next day: cap resets
    assert notifier.notify("new day", "x")


def test_smtp_failure_is_logged_not_raised(smtp, monkeypatch, caplog):
    class Broken(FakeSMTP):
        def login(self, user, pw):
            raise OSError("535 bad credentials")
    monkeypatch.setattr(notifier.smtplib, "SMTP", Broken)
    with caplog.at_level("WARNING"):
        assert notifier.notify("x", "y")
    assert "bad credentials" in caplog.text


def test_send_test_raises_with_the_error(smtp, monkeypatch):
    notifier.send_test()
    assert "Test email" in _sent()[0]["Subject"]
    monkeypatch.setattr(settings, "smtp_host", "")
    with pytest.raises(RuntimeError, match="SMTP_HOST"):
        notifier.send_test()


def test_status_masks_addresses(smtp):
    notifier.notify("x", "y")
    st = notifier.status()
    assert st["to"] == ["m***@test.com", "o***@test.com"] and st["sent_today"] == 1 and st["enabled"]


# ── Held-stock red flags ──────────────────────────────────────────────────────

def test_held_red_flags_only_fresh_and_about_the_stock():
    now = T0
    news = {"XYZ": [{"title": "XYZ downgraded to sell at Citi", "published_at": now - 600, "symbols": ["XYZ"]},
                    {"title": "XYZ files for bankruptcy", "published_at": now - 3 * 3600, "symbols": ["XYZ"]},
                    {"title": "XYZ wins contract", "published_at": now - 60, "symbols": ["XYZ"]}],
            "ABC": [{"title": "Analyst downgrades DEF", "published_at": now - 60,
                     "symbols": ["ABC", "DEF", "GHI", "JKL"]}]}
    got = watch.held_red_flags([{"ticker": "XYZ"}, {"ticker": "ABC"}, {"ticker": "XYZ"}], lambda t: news.get(t, []), now)
    assert got == [("XYZ", "XYZ downgraded to sell at Citi", ["downgrade"])]


# ── Daily summary ─────────────────────────────────────────────────────────────

def _row(ticker, pnl, status="closed", side="long", filters=None, reason="take_profit"):
    return NS(ticker=ticker, pnl=pnl, status=status, side=side, exit_reason=reason,
              features={"filters": filters or {}})


def test_summary_text():
    rows = [_row("AAA", 120.0), _row("BBB", -80.5, reason="stop", filters={"event": "CPI came out at 08:30 ET"}),
            _row("CCC", None, status="open", filters={"event": "CPI", "red_flag": "downgrade"})]
    subject, body = watch.summary_text(rows, {"equity": 95_100.0, "last_equity": 95_000.0},
                                       datetime(2026, 12, 10, 16, 35, tzinfo=watch.ET))
    assert subject == "Day summary: +$100.00, 2 trades"
    assert "wins 1  losses 1  P&L +$39.50" in body and "Still open: CCC" in body
    assert "event        2 flagged, their P&L -$80.50: BBB, CCC" in body
    assert "red_flag     1 flagged" in body


def test_summary_without_account():
    subject, body = watch.summary_text([], None, datetime(2026, 12, 10, 16, 35, tzinfo=watch.ET))
    assert subject == "Day summary: +$0.00, 0 trades" and "  none" in body


# ── Journal hooks ─────────────────────────────────────────────────────────────

def test_close_sends_an_alert(monkeypatch):
    from app.services.trading_engine import day_journal
    sent = []
    monkeypatch.setattr(notifier, "notify", lambda s, b, key=None, force=False: sent.append((s, key)) or True)
    row = NS(id=7, ticker="XYZ", contract_symbol=None, side="long", qty=10, entry_price=100.0,
             entry_time=datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc), features={})
    day_journal._close(row, 102.5, "take_profit", datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc))
    assert sent == [("Closed XYZ +$25.00 (take_profit)", "close:7:XYZ")]
