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

## Results (first and only run, Dec 26, 2026)

Out of sample, 2011-01-03 to 2026-12-24. **All ten passed the lab's rule; none was an improvement.** Every one had a
lower Sharpe than the no-skill portfolio of its universe, so none was added to the shadow ledger.

| Strategy | Return/yr | Sharpe | Worst drop | No-skill Sharpe | No-skill worst drop | p (Holm) | Verdict |
|---|---|---|---|---|---|---|---|
| balanced_vol_target | +7.0% | 0.95 | -16.9% | 0.96 | -22.3% | 0.53 (1.00) | pass only |
| low_max | +11.0% | 0.81 | -27.2% | 0.94 | -33.7% | 0.79 (1.00) | pass only |
| accelerating_momentum | +10.4% | 0.80 | -25.8% | 0.96 | -22.3% | 0.86 (1.00) | pass only |
| risk_parity | +4.8% | 0.75 | -18.2% | 0.96 | -22.3% | 0.83 (1.00) | pass only |
| same_month | +12.0% | 0.71 | -37.9% | 0.94 | -33.7% | 0.96 (1.00) | pass only |
| canary_momentum | +6.8% | 0.68 | -21.4% | 0.96 | -22.3% | 0.92 (1.00) | pass only |
| residual_momentum | +9.7% | 0.61 | -33.3% | 0.94 | -33.7% | 0.98 (1.00) | pass only |
| sell_in_may | +8.1% | 0.59 | -32.0% | 0.96 | -22.3% | 0.98 (1.00) | pass only |
| min_variance | +2.9% | 0.59 | -18.2% | 0.96 | -22.3% | 0.97 (1.00) | pass only |
| channel_breakout | +2.1% | 0.41 | -11.4% | 0.96 | -22.3% | 0.98 (1.00) | pass only |

- `balanced_vol_target` came closest: about the same Sharpe as plain 60/40 with a smaller worst drop, for 2.2 points
  less return a year.
- All ten passing shows how low the lab's rule is in a long bull market: it asks whether a strategy made
  money, not whether it was worth the trouble. Compare against the no-skill portfolio as well.

## Second check: 1996-2004, years never used before

Rules written and committed before the run (Dec 26, 2026). `cd backend; python ../scripts/round_two_early.py`

The lab's data starts in 2003 and its scoring in 2005, so 1996-2004 is fresh. It includes the late-1990s boom and the
2000-2002 crash. Index mutual funds stand in for the ETFs: VFINX (SPY), VWIGX (EFA), VEIEX (EEM), VFITX (IEF),
VUSTX (TLT), VGSIX (VNQ, from mid-1996). There is no usable gold or commodity fund, so those assets are left out.

- Only the seven asset-class strategies. The stock list was chosen by 2005 size, so using it earlier would
  pick stocks by their future.
- Settings are frozen at the ones each strategy uses now. Fills are at the next day's fund price, 5 bp a side.
- **Works** means a higher Sharpe than 60/40 VFINX/VFITX over the same days, with a smaller worst drop.
- With seven tries, one success could be luck. A strategy counts as confirmed only if it also met the
  "improvement" bar in 2011-2026, which none did, so the most this can show is which ones deserve watching.

### Result (one run, Dec 26, 2026)

Six of seven met the "works" bar in 1996-2004. The first three columns are the committed test. The Sharpe ratios over
T-bills are from follow-up checks chosen after seeing it (`scripts/round_two_early_checks.py`); both periods there use today's settings.

| Strategy | Return/yr | Sharpe | Worst drop | Works? | Over T-bills 1996-2004 | ...trading 2 days late | Over T-bills 2011-2026 |
|---|---|---|---|---|---|---|---|
| 60/40 benchmark | +8.7% | 0.79 | -24.3% | - | 0.47 | - | 0.79 |
| canary_momentum | +14.8% | 1.44 | -12.9% | yes | 1.07 | 0.91 | 0.54 |
| min_variance | +8.9% | 1.84 | -5.0% | yes | 1.06 | 1.01 | 0.27 |
| sell_in_may | +13.9% | 1.05 | -22.6% | yes | 0.77 | 0.69 | 0.49 |
| accelerating_momentum | +13.9% | 1.03 | -24.3% | yes | 0.76 | 0.58 | 0.68 |
| risk_parity | +7.7% | 1.24 | -7.1% | yes | 0.65 | 0.64 | 0.51 |
| channel_breakout | +4.7% | 1.27 | -6.0% | yes | 0.27 | 0.22 | 0.27 |
| balanced_vol_target | +5.4% | 0.68 | -24.1% | no | 0.24 | 0.24 | 0.81 |

- **They helped when stocks crashed for years and bonds rallied, and not since.** Five beat 60/40 over T-bills in
  1996-2004. None of those five did in 2011-2026.
- `channel_breakout` only "worked" because the committed test ignored interest on cash (about 4% a year then).
- `balanced_vol_target` is the reverse: weak then, level with 60/40 since. No strategy is clearly ahead in both periods.
- `canary_momentum` and `accelerating_momentum` hold up best against the checks, and are the two worth a forward record.

Both were added to the nightly shadow ledger on Dec 26, 2026 (first decisions: the Dec 28 close).
