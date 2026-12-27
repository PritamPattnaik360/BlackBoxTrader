# Ten more strategies (round two)

Run with `cd backend; python ../scripts/strategy_round_two.py`. Code: `backend/app/services/backtester/round_two.py`.
The rules below were written and committed before the first run on real prices (Dec 26, 2026).

## The strategies

All are long-only, fill at the next open at 5 bp a side, and have their settings re-picked each year from
earlier years only, exactly as in [walk_forward_lab.md](walk_forward_lab.md).

| Strategy | Rule | Source |
|---|---|---|
| `risk_parity` | SPY, TLT, IEF, GLD and DBC, always held, sized by inverse volatility, monthly | Qian 2005 |
| `balanced_vol_target` | 60/40 SPY/IEF, scaled down when its volatility passes a target, weekly | Moreira & Muir 2017 |
| `min_variance` | The long-only lowest-variance mix of 8 asset classes, monthly | Clarke, de Silva & Thorley 2006 |
| `canary_momentum` | Top asset classes by 1-3-6-12-month momentum; moves to bonds as EEM and IEF turn negative | Keller & Keuning 2018 |
| `accelerating_momentum` | SPY or EFA by average 1, 3 and 6-month return; bonds when both are negative | Antonacci variant |
| `sell_in_may` | SPY from November to April, bonds otherwise | Bouman & Jacobsen 2002 |
| `channel_breakout` | 8 asset classes, each bought at an N-day high and sold at an N/2-day low | Donchian |
| `residual_momentum` | Stocks with the best 12-1 month return left after market moves, per unit of risk, monthly | Blitz, Huij & Martens 2011 |
| `low_max` | Stocks with the smallest best-days of the past month (avoids lottery stocks), monthly | Bali, Cakici & Whitelaw 2011 |
| `same_month` | Stocks that did best in the same calendar month of past years, monthly | Heston & Sadka 2008 |

## How they are judged

1. **Pass:** the lab's fixed rule.
2. **Improvement:** a pass, and out-of-sample Sharpe above the no-skill portfolio of its universe with a
   smaller worst drop. That portfolio is 60/40 SPY/IEF for the asset-class strategies, and all 2005 stocks
   held equally for the stock strategies.
3. **Proven:** an improvement whose Sharpe advantage survives a paired block bootstrap (5,000 draws, 63-day
   average blocks) at p <= 0.05 after a Holm correction for ten strategies.

Improvements go into the nightly shadow ledger for a forward record. Only a proven one would be proposed
for paper orders.

**Known weaknesses:** this period has now been searched with 34 portfolio strategies. The stock list has some
survivorship bias, which the equal-weight benchmark shares.
