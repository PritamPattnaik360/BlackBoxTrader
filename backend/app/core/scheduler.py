import asyncio
import logging
from datetime import datetime, timezone
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from app.config import settings

logger = logging.getLogger(__name__)
scheduler = AsyncIOScheduler()


async def _refresh_bias():
    from app.services.strategy import market_bias
    await asyncio.to_thread(market_bias.refresh_bias, True)


async def _market_news():
    from app.services.alerts import watch
    from app.services.news import market_monitor
    if await asyncio.to_thread(market_monitor.poll_if_in_hours) is not None:
        await asyncio.to_thread(watch.check_held_news)


async def _blend_tick():
    from app.services.blend import live
    await asyncio.to_thread(live.tick)


async def _gap_scan():
    from app.services.universe import gap_scanner
    if settings.gap_scanner_enabled:
        await asyncio.to_thread(gap_scanner.scan_if_weekday)


def start():
    from app.tasks.signal_scan import run_signal_scan
    from app.tasks.portfolio_sync import run_portfolio_sync
    from app.tasks.risk_guard import run_risk_guard
    from app.tasks.adaptive_optimize import run_adaptive_optimize
    from app.tasks.signal_outcome_seeder import run_signal_outcome_seeder
    from app.tasks.day_trade_flatten import run_day_trade_flatten
    from app.services.adaptive.daily_learner import run_daily_learning
    from app.services.trading_engine.day_journal import reconcile as reconcile_day_trades

    scheduler.add_job(run_signal_scan, "interval", seconds=settings.signal_scan_interval, id="signal_scan", replace_existing=True)
    scheduler.add_job(run_portfolio_sync, "interval", seconds=settings.portfolio_sync_interval, id="portfolio_sync", replace_existing=True)
    # Circuit breaker + hard per-position stops (liquidates on a major loss)
    scheduler.add_job(run_risk_guard, "interval", seconds=settings.risk_guard_interval, id="risk_guard",
                      replace_existing=True, max_instances=1, coalesce=True)
    # Run a full optimization pass every 2 hours regardless of trade count
    scheduler.add_job(run_adaptive_optimize, "interval", hours=2, id="adaptive_optimize", replace_existing=True)
    # Convert past signals into LLM training samples every 30 minutes
    scheduler.add_job(run_signal_outcome_seeder, "interval", minutes=30, id="signal_seeder", replace_existing=True)
    # Day trades are never held overnight: flatten at 15:50 ET, retry at 15:56
    scheduler.add_job(run_day_trade_flatten, "cron", day_of_week="mon-fri", hour=15, minute=50,
                      timezone="America/New_York", id="day_trade_flatten", replace_existing=True)
    scheduler.add_job(run_day_trade_flatten, "cron", day_of_week="mon-fri", hour=15, minute=56,
                      timezone="America/New_York", id="day_trade_flatten_retry", replace_existing=True)
    # Close out the day-trade journal (exit price / P&L / reason) and enforce same-day profit-taking
    scheduler.add_job(reconcile_day_trades, "interval", seconds=60, id="day_trade_reconcile", replace_existing=True)
    # Nightly self-improvement: re-weight algorithms by what actually predicted returns,
    # and tune day-trade stop/target from the journal (after the close, once bars are final)
    scheduler.add_job(run_daily_learning, "cron", day_of_week="mon-fri", hour=16, minute=30,
                      timezone="America/New_York", id="daily_learning", replace_existing=True)
    # Bull/bear bias (SPY trend + VIX) — also computed once at startup
    scheduler.add_job(_refresh_bias, "interval", minutes=30, id="market_bias",
                      replace_existing=True, next_run_time=datetime.now(timezone.utc))
    # Market news mood + shock flag (keyless RSS + Alpaca), weekdays 07:00-16:30 ET; checks the hours itself
    scheduler.add_job(_market_news, "interval", minutes=5, id="market_news", replace_existing=True,
                      max_instances=1, coalesce=True, next_run_time=datetime.now(timezone.utc))
    # Pre-market gap + news scan; its picks join the session's day-trade candidates (gap_scanner_enabled)
    for minute in (15, 28):
        scheduler.add_job(_gap_scan, "cron", day_of_week="mon-fri", hour=9, minute=minute,
                          timezone="America/New_York", id=f"gap_scan_{minute}", replace_existing=True)
    # Day summary email (only when ALERT_EMAIL_ENABLED)
    from app.services.alerts.watch import send_daily_summary
    scheduler.add_job(send_daily_summary, "cron", day_of_week="mon-fri", hour=16, minute=35,
                      timezone="America/New_York", id="daily_summary_email", replace_existing=True)
    # Risk-managed blend (notebooks/risk_managed_blend.ipynb): its own clock inside, keyed to each session's open/close
    if settings.blend_enabled:
        scheduler.add_job(_blend_tick, "interval", seconds=20, id="blend_tick", replace_existing=True,
                          max_instances=1, coalesce=True, next_run_time=datetime.now(timezone.utc))
        logger.info("Risk-managed blend enabled")
    scheduler.start()
    logger.info("Scheduler started")


def stop():
    if scheduler.running:
        scheduler.shutdown(wait=False)
