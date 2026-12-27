"""
Idle cash into a T-bill fund (settings.blend_cash_sweep, off by default).

About three quarters of the blend's equity sits in cash overnight. This holds that cash in a T-bill ETF
(settings.blend_cash_etf). Rules and evidence: scripts/research_cash_sweep.py. The extra return is
interest, not skill, and moves with short-term rates.

  target = min(cash + the T-bills already held - 2% of equity, 1.8 x equity - other overnight positions)

`cash` is Alpaca's cash balance, which includes the proceeds of shorts, so buying up to it creates no
margin debit. Trades once a day, before the noise sleeve's first decision: any excess is sold at once; a
shortfall is bought when it passes 5% of equity, or the morning after monthly orders fill.
"""
from __future__ import annotations

BUFFER = 0.02      # of equity, left in cash
GROSS_CAP = 1.8    # x equity, all overnight positions (Reg T allows 2)
BAND = 0.05        # of equity, smallest routine purchase


def target_value(equity: float, idle_cash: float, other_gross: float) -> float:
    """Dollars of T-bills to hold. `idle_cash` counts the T-bills already held as cash."""
    return max(0.0, min(idle_cash - BUFFER * equity, GROSS_CAP * equity - other_gross))


def should_trade(held: float, target: float, equity: float, top_up: bool) -> bool:
    return held > target or target - held > BAND * equity or (top_up and target > held)


def after_monthly_orders(equity: float, weights: dict[str, float], vol_weight: float,
                         momentum_targets: dict[str, float]) -> tuple[float, float]:
    """(idle cash, other gross) once the SPY and momentum sleeves hold these targets."""
    spy = weights["vol_spy"] * vol_weight * equity
    capital = weights["momentum"] * equity
    long = sum(w for w in momentum_targets.values() if w > 0) * capital
    short = -sum(w for w in momentum_targets.values() if w < 0) * capital
    return equity - spy - long + short, spy + long + short
