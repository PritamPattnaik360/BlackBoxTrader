"""
Fixed rules of the risk-managed blend (research notebook notebooks/risk_managed_blend.ipynb, PREREG Experiments 6-7).

These are the pre-registered values the notebook's results were produced with. They are constants on
purpose: tuning them on the same history would undo the point of fixing them in advance.
"""
from dataclasses import dataclass

TRADING_DAYS = 252
ETF_COST = 0.0001    # 1 bp per side on ETF notional (SPY, QQQ, the SPY proxy)
STOCK_COST = 0.0005  # 5 bp per side on stock notional
BORROW = 0.005       # per year on short notional


@dataclass(frozen=True)
class NoiseParams:
    """Intraday noise-area configuration. Prices are dollars per share; rates are per year."""

    band_days: int = 14        # prior sessions averaged for the noise band
    vol_days: int = 14         # prior daily returns for the volatility target
    check_every: int = 30      # minutes between decisions
    target_vol: float = 0.01   # daily volatility the position is sized to (half leverage, 6b)
    max_leverage: float = 2.0  # half leverage (6b)
    cost_bps: float = 1.0      # per side, on fill notional
    borrow_rate: float = BORROW  # on short notional, for each day a short is held
    official_close_exit: bool = True


NOISE = NoiseParams()
NOISE_SYMBOLS = ("SPY", "QQQ")
STARTING_EQUITY = 100_000.0  # per noise leg in simulations; returns are per $ so the level barely matters

# Vol-managed SPY: weight min(VOL_CAP, c / RV21) set at each month-end.
VOL_CAP = 1.5
RV_DAYS = 21
RV_MIN_HISTORY = 12  # month-end RV21 values needed before c (their running mean) is used

# Momentum 6a: beta-neutral, vol-scaled 12-1 momentum, top/bottom decile of the 1,000 most-traded stocks.
UNIVERSE_SIZE = 1000
MIN_PRICE = 5.0
HISTORY_DAYS = 253     # complete closes needed to enter the universe
LIQUIDITY_DAYS = 63    # median dollar volume window
LOOKBACK = 252         # signal from close t - LOOKBACK ...
SKIP = 21              # ... to close t - SKIP
BUCKETS = 10
BETA_DAYS = 252
BETA_SHRINK = 0.6      # beta = 0.6 * OLS beta + 0.4
SCALE_DAYS = 126
TARGET_VOL = 0.12
MAX_SCALE = 2.0
MOMENTUM_DELAY = 1     # decision at close t fills at close t + 1

# Blend: inverse-vol weights over the last BLEND_WINDOW sessions, from returns through close i - BLEND_LAG.
BLEND_WINDOW = SCALE_DAYS
BLEND_LAG = 1          # Experiment 7 timing fix (R1): monthly weights use the previous close
VOL_LAG = 1            # same fix for the SPY weight

# Paper-trading stop: 5th percentile of six-month max drawdowns in the notebook's block bootstrap.
STOP_DRAWDOWN = 0.054

# Alpaca's daily history starts on 2016-01-04. The notebook's first vol weight is set at the 2017-01-31
# close, so its RV21 history also starts with February 2016; starting here reproduces that.
VOL_HISTORY_START = "2016-01-01"
DAILY_START = "2016-01-01"
