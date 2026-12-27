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

## Results (first and only run, Dec 26, 2026)

**No improvement found.** No news series led an indicator, none of the six strategies met all five marks, and our
headline reader does not follow the Fed's index. Nothing here is used for trading or added to the shadow ledger.

### Part A

| Target | Predictor | t | Forecast error reduction | Leads? |
|---|---|---|---|---|
| claims, next 3 months | news level | +0.06 | +1.1% | no |
| claims, next 3 months | news change | +0.77 | -4.7% | no |
| claims, next 3 months | policy uncertainty | +0.61 | +1.1% | no |
| credit spread, next month | news level | +0.34 | -0.3% | no |
| credit spread, next month | news change | +0.71 | -0.2% | no |
| credit spread, next month | policy uncertainty | -1.31 | -0.3% | no |
| SPY, next month | news level | +0.25 | -0.4% | no |
| SPY, next month | news change | -1.04 | -0.2% | no |
| SPY, next month | policy uncertainty | +0.74 | -0.6% | no |

### Part B: out of sample, 2011-01-03 to 2026-12-24

| Strategy | Return/yr | Sharpe | Worst drop | Average in SPY | Static mix Sharpe | Luck p (Holm) | Marks missed |
|---|---|---|---|---|---|---|---|
| SPY held | +13.4% | 0.85 | -32.0% | - | - | - | benchmark |
| price_trend (no news) | +10.0% | 0.82 | -19.7% | - | - | - | benchmark |
| news_trend | +4.9% | 0.46 | -33.8% | 49% | 1.00 | 0.82 (1.00) | beats SPY, beats price trend, beats static mix, timing beats luck |
| news_guarded_trend | +8.9% | 0.70 | -29.8% | 85% | 0.88 | 0.79 (1.00) | beats SPY, beats price trend, beats static mix, timing beats luck |
| claims_guarded_trend | +10.6% | 0.73 | -32.0% | 93% | 0.85 | 0.95 (1.00) | beats SPY, beats price trend, beats static mix, timing beats luck |
| credit_guarded_trend | +10.9% | 0.87 | -19.6% | 83% | 0.88 | 0.12 (0.73) | beats static mix, timing beats luck |
| macro_vote | +8.2% | 0.85 | -24.9% | 63% | 0.95 | 0.32 (1.00) | beats static mix, timing beats luck |
| macro_vote_vol | +6.9% | 0.78 | -21.4% | 59% | 0.96 | 0.53 (1.00) | beats SPY, beats price trend, beats static mix, timing beats luck |

- `credit_guarded_trend` came closest: slightly above SPY's Sharpe with a -19.6% worst drop. But a static mix with the
  same average weights did as well, and one in eight randomly shifted copies matched it.
- Every static SPY/IEF mix beat the strategy it was matched to. Holding bonds helped; timing them with news did not.

### Part C

Over 85 days with enough data (8 economy headlines a day), the correlation with the Fed's index was +0.17 for levels and
+0.22 for changes. The archive has too few economy headlines to rebuild the index.
