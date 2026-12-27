from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Literal

# Always resolve .env relative to this file (backend/.env) regardless of cwd
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

# Explicitly load .env into os.environ BEFORE pydantic-settings reads them.
# This guarantees keys are available even if pydantic-settings env_file parsing
# silently skips the file (e.g. encoding, reload, or version quirks).
try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=str(_ENV_FILE), override=False)
except Exception:
    pass  # dotenv is optional; pydantic-settings env_file is the fallback


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(_ENV_FILE), extra="ignore")

    # Alpaca
    alpaca_api_key: str = ""
    alpaca_secret_key: str = ""
    trading_mode: Literal["paper", "live"] = "paper"

    # Database
    use_sqlite: bool = True
    database_url: str = "sqlite+aiosqlite:///./blackbox.db"

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    use_redis: bool = False  # graceful fallback to in-memory cache

    # News APIs
    newsapi_key: str = ""
    gnews_api_key: str = ""

    # Scheduler intervals (seconds)
    signal_scan_interval: int = 300      # 5 minutes (intraday)
    portfolio_sync_interval: int = 60    # 1 minute
    order_poll_interval: int = 30        # 30 seconds

    # Risk defaults
    max_position_pct: float = 0.10       # 10% of portfolio per position
    max_drawdown_halt_pct: float = 0.15  # halt if 15% below peak
    daily_loss_halt_pct: float = 0.05    # halt if day P&L < -5%
    market_crash_halt_pct: float = 0.03  # halt if SPY is down 3%+ on the day
    max_gross_exposure_pct: float = 0.60  # no new long entries once long positions are this share of equity
    risk_off_spy_drop_pct: float = 0.01   # no new long entries while SPY is down this much on the day
    flatten_on_halt: bool = True         # liquidate all positions when the breaker trips
    position_max_loss_pct: float = 0.15  # hard stop: close any stock position down 15%
    option_max_loss_pct: float = 0.50    # hard stop: close any option position down 50%
    risk_guard_interval: int = 30        # seconds between circuit-breaker checks
    risk_per_trade_pct: float = 0.01     # 1% of equity risked per trade
    max_open_positions: int = 20
    default_stop_atr_multiplier: float = 2.0
    options_target_dte: int = 30

    # Options trading â€” off by default. When enabled, BUY signals open long
    # calls and SELL signals open long puts (still no short-selling â€” a
    # bearish view is expressed by buying a put, not shorting shares).
    enable_options_trading: bool = False

    # Day-trade-only mode (default): autonomous BUYs are only opened as intraday
    # trades — tight stop, same-day take-profit, flattened before the close — and
    # never held overnight. Set DAY_TRADE_ONLY=false to also allow multi-day swing positions.
    entries_paused: bool = False         # autopilot opens nothing new; exits, stops and the risk guard keep working
    day_trade_only: bool = True

    # Hard entry gates for day trades, applied in the executor so neither the bias
    # profiles' threshold discounts nor the nightly learner can loosen them.
    # Paper journal 2026-10-09..21: entries scoring < 0.30 lost $1,074 over 14 trades.
    # Entries scoring >= 0.30 were profitable at every hour, so the cutoff defaults to the
    # existing 15:30 window end; tighten it only if more data shows late entries losing.
    day_trade_min_score: float = 0.30
    day_trade_entry_cutoff: str = "15:30"   # ET, HH:MM; no new day-trade entries after this
    # VWAP confirmation: intraday_vwap is tanh(30 x % above session VWAP), so 0.35 means price
    # is ~1.2%+ above VWAP. Journal 2026-10-09..22 (score >= 0.30): below it 46% wins and
    # -$291; at/above it 65% wins and +$2,103.
    day_trade_min_vwap: float = 0.35

    # Force one small trade per scan when nothing qualifies, to seed learning outcomes.
    # Off by default: those sub-threshold trades were the biggest P&L drain.
    force_learning_trade: bool = False

    # Local LLM trading signal (Ollama). Paused by default: ~15s/ticker made scans overrun
    # their interval, and the quant algorithms carry the trading decision. When True it
    # still only runs during market hours. The advisor chat is unaffected.
    llm_signal_enabled: bool = False

    # Indicator factor (quant_engine/indicator_signal.py): ADX + Supertrend trend, money flow
    # (Chaikin Money Flow, MFI, OBV) and stochastic/CCI from daily OHLCV. This share of the blend
    # goes to it and the profile's other weights scale down to fit. 0 turns it off.
    # Judge it with the `indicator_ensemble` backtest strategy (scripts/compare_strategies.py).
    # Off by default until it passes an out-of-sample test (see docs/walk_forward_lab.md).
    indicator_signal_weight: float = 0.0
    # Live strategies factor (quant_engine.strategy_signals): the daily strategies listed in
    # live_strategies vote on each stock's latest bar (fresh entry +1, holding +0.5, flat 0,
    # fresh exit -1) and the average gets this share of the blend. 0 turns it off.
    # Chosen because each was profitable on real prices in every backtest window (see the PR).
    # Off by default: the five were picked on the same backtests that judged them, so their
    # results are optimistic. Turn on only after a walk-forward or shadow record supports it.
    strategy_signal_weight: float = 0.0
    live_strategies: str = "calm_trend,obv_breakout,absolute_momentum,high_52w,keltner_trend"

    # Nightly self-learning (component weights + day-trade stop/target tuning).
    # See app/services/adaptive/daily_learner.py. Set LEARNING_ENABLED=false to freeze the algos.
    learning_enabled: bool = True

    # Short-selling day trades in BEARISH markets. When the market bias is "bear", strong
    # intraday breakdowns are shorted (stop above, take-profit below, covered by 15:50 ET) and
    # a bounce is never held overnight. Needs an Alpaca account with shorting enabled and a
    # shortable, easy-to-borrow stock. In LIVE mode it also needs ALLOW_SHORT_LIVE=true.
    enable_short_day_trades: bool = True
    allow_short_live: bool = False
    gap_scanner_enabled: bool = True     # 09:15 / 09:28 ET: up to 5 stocks gapping 3%+ on pre-market volume join the day picks

    # News & event entry filters (app/services/filters): "off", "log" (record what the filter would skip,
    # trade anyway; the default while each filter proves itself) or "enforce" (skip the trade)
    event_filter_mode: str = "log"        # around Fed decisions and CPI / jobs / GDP / PCE releases
    earnings_filter_mode: str = "log"     # stock reports earnings today or reported last night
    red_flag_filter_mode: str = "log"     # stock has a red-flag headline (offering, probe, downgrade, ...)
    news_shock_filter_mode: str = "log"   # burst of strongly negative market-wide news
    spy_breadth_filter_mode: str = "log"  # SPY below its VWAP or most stocks below their open
    news_bias_mode: str = "log"           # market news tone as a vote in the bull/neutral/bear bias

    # Email alerts (app/services/alerts): trades, circuit breaker, red-flag news on held stocks, news shock,
    # daily summary at 16:35 ET. Gmail: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587 and an app password.
    alert_email_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587                  # 587 = STARTTLS, 465 = SSL
    smtp_user: str = ""
    smtp_password: str = ""
    alert_email_to: str = ""             # comma-separated addresses

    # Risk-managed three-sleeve blend (research notebook notebooks/risk_managed_blend.ipynb; app/services/blend).
    # Off by default. It holds 100+ long/short stock positions overnight, so it trades its own Alpaca
    # paper account (BLEND_ALPACA_API_KEY / BLEND_ALPACA_SECRET_KEY), out of reach of the main bot's
    # end-of-day flatten, hard stops and breaker. BLEND_USE_MAIN_ACCOUNT=true makes it take over the main
    # account instead (all of its positions); the autopilot must then be off.
    blend_enabled: bool = False
    blend_alpaca_api_key: str = ""
    blend_alpaca_secret_key: str = ""
    blend_paper: bool = True
    blend_use_main_account: bool = False
    blend_dry_run: bool = False          # log the orders it would send instead of sending them
    blend_live_feed: str = "iex"         # today's minute bars: "iex" (free data plan) or "sip" (paid plan)
    blend_spy_proxy: str = "VOO"         # S&P 500 fund the vol-managed sleeve holds (never nets with SPY day trades)
    blend_cash_sweep: bool = False       # hold idle cash in a T-bill ETF (app/services/blend/sweep.py)
    blend_cash_etf: str = "SGOV"         # the T-bill ETF; reserved for the sweep on the blend account
    blend_stop_drawdown: float = 0.054   # close everything and halt below this fall from the equity high

    # Autonomous trading â€” set AUTO_START_AUTONOMOUS=true in .env to enable on boot
    auto_start_autonomous: bool = False

    # Signal thresholds
    buy_signal_threshold: float = 0.3
    sell_signal_threshold: float = -0.3

    @property
    def alpaca_base_url(self) -> str:
        if self.trading_mode == "live":
            return "https://api.alpaca.markets"
        return "https://paper-api.alpaca.markets"

    @property
    def alpaca_data_url(self) -> str:
        return "https://data.alpaca.markets"


settings = Settings()
