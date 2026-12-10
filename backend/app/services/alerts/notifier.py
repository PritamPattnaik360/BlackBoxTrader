"""
Email alerts over SMTP (standard library only). Sending happens on a background thread, so the bot never
waits on the mail server.

Settings (backend/.env): ALERT_EMAIL_ENABLED, SMTP_HOST, SMTP_PORT (587 = STARTTLS, 465 = SSL),
SMTP_USER, SMTP_PASSWORD (for Gmail, an app password), ALERT_EMAIL_TO (comma-separated).

Limits: the same alert (same key) is not repeated within 30 minutes, and at most 40 emails go out a day.
The daily summary and the test email ignore both limits.
"""
import logging
import smtplib
import ssl
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from app.config import settings

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
DEDUPE_S = 30 * 60
DAILY_CAP = 40
SUBJECT_PREFIX = "[BlackBoxTrader] "

_lock = threading.Lock()
_last_sent: dict[str, float] = {}
_day: str | None = None
_count = 0
_cap_logged = False


def recipients() -> list[str]:
    return [a.strip() for a in str(getattr(settings, "alert_email_to", "") or "").split(",") if a.strip()]


def configured() -> bool:
    return bool(getattr(settings, "smtp_host", "")) and bool(recipients())


def enabled() -> bool:
    return bool(getattr(settings, "alert_email_enabled", False)) and configured()


def _message(subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = SUBJECT_PREFIX + subject
    msg["From"] = settings.smtp_user or recipients()[0]
    msg["To"] = ", ".join(recipients())
    msg.set_content(body)
    return msg


def _deliver(msg: EmailMessage) -> None:
    """Blocking SMTP send; raises on failure."""
    host, port = settings.smtp_host, int(settings.smtp_port or 587)
    ctx = ssl.create_default_context()
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
    with server:
        if port != 465:
            server.starttls(context=ctx)
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)


def _send_bg(msg: EmailMessage) -> None:
    try:
        _deliver(msg)
        logger.info(f"[ALERT] emailed: {msg['Subject']}")
    except Exception as e:
        logger.warning(f"[ALERT] email failed ({msg['Subject']}): {e}")


def _allow(key: str, now: float, force: bool) -> bool:
    """Dedupe + daily cap bookkeeping. Caller holds _lock."""
    global _day, _count, _cap_logged
    today = datetime.fromtimestamp(now, ET).date().isoformat()
    if today != _day:
        _day, _count, _cap_logged = today, 0, False
    if force:
        return True
    last = _last_sent.get(key)
    if last is not None and now - last < DEDUPE_S:
        return False
    if _count >= DAILY_CAP:
        if not _cap_logged:
            _cap_logged = True
            logger.warning(f"[ALERT] daily cap of {DAILY_CAP} emails reached; further alerts today are logged only")
        return False
    _last_sent[key] = now
    _count += 1
    return True


def notify(subject: str, body: str, key: str | None = None, force: bool = False) -> bool:
    """Queue an alert email. Returns True if one was queued (False if off, repeated, or over the cap)."""
    if not enabled():
        return False
    with _lock:
        if not _allow(key or subject, time.time(), force):
            logger.debug(f"[ALERT] suppressed: {subject}")
            return False
    threading.Thread(target=_send_bg, args=(_message(subject, body),), daemon=True, name="alert-email").start()
    return True


def send_test() -> None:
    """Blocking test email; raises with the SMTP error so the caller can show it."""
    if not configured():
        raise RuntimeError("Email alerts aren't set up: SMTP_HOST and ALERT_EMAIL_TO are needed in backend/.env")
    now = datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")
    _deliver(_message("Test email", f"Alerts from BlackBoxTrader reach this address.\n\nSent {now}.\n"
                                    f"Alerts are {'ON' if enabled() else 'OFF (ALERT_EMAIL_ENABLED=false)'}."))


def status() -> dict:
    to = recipients()
    masked = [a[0] + "***" + a[a.index("@"):] if "@" in a else "***" for a in to]
    with _lock:
        today = datetime.fromtimestamp(time.time(), ET).date().isoformat()
        sent = _count if _day == today else 0
    return {"enabled": enabled(), "configured": configured(), "to": masked,
            "sent_today": sent, "daily_cap": DAILY_CAP}
