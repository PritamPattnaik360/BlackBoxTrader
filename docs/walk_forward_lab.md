# Walk-forward strategy lab

`scripts/walk_forward_lab.py` tests 18 portfolio strategies (`backend/app/services/backtester/portfolio_strategies.py`)
so that the reported numbers come from years the strategy's settings were never fitted to.
`scripts/collected_signal_study.py` does the same for the signals the bot itself has logged.

## The pass rule (written before the first real-price run)

Each strategy has a small grid of settings (2 to 9). Starting in 2011, every calendar year is
traded with the setting that had the best Sharpe from 2005 through the end of the previous year.
Those years stitched together are the out-of-sample (OOS) record. Orders decided at a close fill at
the next open, paying 5 bp per side.

A strategy passes only if all of these hold:

1. OOS Sharpe of at least 0.4
2. OOS CAGR above zero when costs are tripled to 15 bp per side
3. OOS CAGR above zero in both halves of the OOS span (2011 to mid-2018, mid-2018 to now)
4. The median setting of its grid is also profitable over the OOS span, so the result doesn't
   hang on one lucky setting

Beating buy-and-hold is reported but not required: several of these are built to hold less risk
than the market, not to outrun it.

## What it guards against, and what it doesn't

- **Parameter overfitting:** settings are chosen on past years only; the "hindsight" column shows
  what a plain whole-history backtest would have reported, for comparison.
- **Look-ahead:** `tests/unit/test_walk_forward.py` checks that every strategy's weights up to a date
  don't change when later bars are removed, and that the yearly pick ignores the year it trades.
- **Costs:** 5 bp per side on every change in position, rerun at 15 bp.
- **Survivorship:** the stock universe is the largest US companies of 2005 that still trade, not
  today's winners. Companies that vanished since (Wachovia, Merrill, Time Warner...) can't be
  downloaded, so some bias remains. The ETF universe doesn't have this problem.
- **Strategy selection:** 18 strategies were tried: 14 set before any real-price run, and 4 more
  (marked † in the results) added after seeing that run. With that many, one or two can pass by
  luck, so a pass is evidence, not proof. The ideas come from published research, not from this data.
- **Cost stress:** the 15 bp run reuses the base run's yearly picks, so it charges more for the
  same trades instead of letting the pick change.
- **Not covered:** borrow costs (all long-only), taxes, and capacity. Results are daily-bar backtests,
  not live fills.
