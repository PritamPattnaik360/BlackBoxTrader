# Macro news study: does reading economic news improve the portfolios?

The headline study showed that single-stock headlines don't predict single-stock moves at our speed.
This tests a different use of news: slow, economy-wide news and indicators deciding how much
stock-market risk to hold. Run with `cd backend; python ../scripts/macro_news_lab.py`.

Everything in "Rules" was written and committed before the first run on real data (Dec 26, 2026).

## Rules

### Data and when it counts as known

| Series | What it is | Known after |
|---|---|---|
| `news` | San Francisco Fed Daily News Sentiment Index (economic articles in US newspapers, since 1980) | 7 days |
| `epu` | US daily Economic Policy Uncertainty index (count of newspaper articles, FRED `USEPUINDXD`) | 2 days |
| `claims` | Initial jobless claims, 4-week average (FRED `ICSA`) | 6 days after the week ends |
| `credit` | Baa corporate yield minus the 10-year Treasury (FRED `BAA10Y`) | 2 days |

### Part A: does news lead the indicators?

At each month end since 1990: predictors are the news level (z-score against the past 5 years), the
3-month change in news, and the policy-uncertainty z-score. Targets are the next 3 months' change in log
claims, the next month's change in the credit spread, and SPY's next-month return (from 1993). Each regression
also includes the target's own latest change. A predictor "leads" a target if its Newey-West |t| is at
least 2.8 (nine tests are run) and it lowers the forecast error of an expanding-window forecast from
2005 on, against the same regression without it.

### Part B: six strategies

They hold SPY or IEF, decide on the first session of each week, and fill at the next open at 5 bp a side.
The yearly walk-forward choice of settings is the lab's. "Bad" means worse than the series' own average over
the past L sessions (L = 126 or 252).

| Strategy | Rule |
|---|---|
| `news_trend` | SPY while the 20-session mean of news is above its L-session mean, otherwise IEF |
| `news_guarded_trend` | SPY, unless news is bad AND SPY is below its 200-day average, then IEF |
| `claims_guarded_trend` | The same, with claims in place of news |
| `credit_guarded_trend` | The same, with the credit spread in place of news |
| `macro_vote` | SPY weight = share of 5 votes that are good (SPY trend, news, claims, credit, policy uncertainty); rest IEF |
| `macro_vote_vol` | `macro_vote` (L = 252), with SPY's weight also scaled to a volatility target of 10, 15 or 20% |

### What counts as an improvement (all five)

1. It passes the lab's fixed rule ([walk_forward_lab.md](walk_forward_lab.md)).
2. Out-of-sample Sharpe above SPY's, with a smaller worst drop.
3. Out-of-sample Sharpe above `price_trend`: the same 200-day SPY/IEF switch with no news or macro input.
4. Out-of-sample Sharpe above a static SPY/IEF mix with the same average weights.
5. Timing beats luck: its weights are moved in time by a random offset 2,000 times; its Sharpe must beat
   those copies at p <= 0.05 after a Holm correction for six strategies.

### Part C: our own headline reader

The built-in headline rules score each day's economy headlines in the Alpaca archive (Apr-Dec 2026). The
question is whether that score follows the Fed's index, so it could fill the index's one-week delay.
Useful means a correlation of 0.5 or more between 10-day averages, and 0.3 or more between their
10-day changes.

### Known weaknesses

- The Fed's index was first published in 2020. Earlier values were computed later with a fixed method, and
  day effects can be revised. Claims are also revised (seasonal factors). These are today's values, not
  what a trader saw on the day.
- 2011-2026 has been studied many times in this repo, and the ideas come from papers written about the
  same period. A pass earns a place in the shadow ledger, not real orders.
