# Walk-forward results (Dec 25, 2026)

From the `Walk-forward lab` workflow run on branch `claude/ten-strategies`
(run 51725659864), real Yahoo Finance prices from 2003. How to read them and the pass rule:
[walk_forward_lab.md](walk_forward_lab.md). Rerun with `cd backend; python ../scripts/walk_forward_lab.py`.

## Summary

- 13 of 18 strategies passed the fixed rule (9 of the 14 set up front, and all 4 added later).
- They make money out of sample, mostly with smaller drawdowns than the market, but none beat
  simply holding SPY (+13.4% a year, Sharpe 0.85) or a 60/40 SPY/IEF mix (Sharpe 0.96) on
  return or risk-adjusted return over 2011-2026, a strong bull market that penalizes time in cash.
- A plain whole-history backtest ("hindsight", which also covers 2005-2010) put most of them 0.05 to
  0.15 Sharpe above their out-of-sample record; three did better out of sample. The small grids
  kept the gap modest.
- The bot's own logged signals (Oct 13 to Dec 18, 2026) show no rule that holds up on held-out
  days: every train/test result is within noise (|t| < 1.7), and several flip sign between halves.

### Walk-forward out-of-sample, real prices (Yahoo)
OOS 2011-01-03 to 2026-12-24, settings re-picked each year from earlier years only, next-open fills, 5 bp/side

| Strategy | Pass | OOS CAGR | OOS Sharpe | Max DD | In market | CAGR @15bp | 1st half | 2nd half | Median setting | Hindsight CAGR / Sharpe |
|---|---|---|---|---|---|---|---|---|---|---|
| vol_target | yes | +10.4% | 0.84 | -19.8% | 87% | +10.2% | +7.8% | +12.9% | +11.1% | +9.4% / 0.75 |
| asset_class_momentum† | yes | +9.0% | 0.84 | -19.6% | 94% | +8.4% | +7.2% | +10.8% | +6.0% | +11.2% / 0.90 |
| low_volatility | yes | +10.5% | 0.83 | -25.0% | 100% | +9.9% | +10.8% | +10.4% | +10.2% | +9.0% / 0.70 |
| trend_switch | yes | +9.6% | 0.78 | -31.5% | 96% | +9.2% | +9.6% | +9.6% | +10.5% | +10.7% / 0.88 |
| near_52w_high | yes | +9.2% | 0.76 | -17.1% | 85% | +7.9% | +9.0% | +9.8% | +9.0% | +9.4% / 0.80 |
| trend_risk_parity | yes | +3.8% | 0.74 | -7.8% | 64% | +3.5% | +2.4% | +5.2% | +3.8% | +5.1% / 0.87 |
| breadth_timing† | yes | +8.2% | 0.70 | -27.4% | 83% | +8.0% | +8.5% | +8.3% | +10.0% | +10.2% / 0.85 |
| low_vol_trend† | yes | +6.8% | 0.68 | -15.4% | 85% | +6.1% | +6.6% | +7.3% | +6.7% | +7.4% / 0.78 |
| ibs_reversion | yes | +4.4% | 0.66 | -15.4% | 22% | +1.2% | +2.2% | +6.7% | +4.1% | +3.2% / 0.52 |
| sector_momentum | yes | +8.3% | 0.64 | -20.2% | 87% | +7.8% | +7.2% | +9.3% | +9.4% | +8.7% / 0.67 |
| bond_gold_trend† | yes | +4.1% | 0.60 | -15.4% | 59% | +3.8% | +3.2% | +4.9% | +3.7% | +5.3% / 0.72 |
| xs_momentum | yes | +7.9% | 0.58 | -23.7% | 83% | +7.0% | +9.4% | +6.7% | +6.0% | +9.4% / 0.68 |
| dual_momentum | yes | +6.7% | 0.55 | -31.0% | 100% | +6.1% | +8.3% | +5.2% | +6.3% | +7.8% / 0.63 |
| pullback_in_uptrend | no | +5.4% | 0.52 | -16.3% | 55% | -2.9% | +4.5% | +6.4% | +5.8% | +5.1% / 0.49 |
| short_term_reversal | no | +6.5% | 0.42 | -38.0% | 100% | -2.2% | +6.7% | +6.6% | +6.3% | +6.9% / 0.44 |
| turn_of_month | no | +3.2% | 0.39 | -22.3% | 29% | +0.7% | +2.0% | +4.2% | +2.4% | +2.3% / 0.29 |
| rsi2_etf | no | +1.8% | 0.32 | -16.1% | 14% | -0.2% | +0.2% | +3.4% | +2.1% | +2.3% / 0.40 |
| vix_spike | no | +0.1% | 0.06 | -42.1% | 18% | -1.4% | +4.1% | -3.8% | +1.2% | +1.9% / 0.23 |

† added after the first real-price run of the other strategies, judged by the same rule.

### Benchmarks over the same OOS span

| Benchmark | CAGR | Sharpe | Max DD |
|---|---|---|---|
| SPY buy & hold | +13.4% | 0.85 | -32.0% |
| 60/40 SPY/IEF | +9.2% | 0.96 | -22.3% |
| Equal-weight 2005 stocks | +14.6% | 0.94 | -33.7% |
| Equal blend of the 13 passing strategies* | +7.9% | 0.92 | -12.8% |

*Picked using the OOS results, so this row is optimistic. Average pairwise correlation of their daily returns: 0.50.

### Settings in use now (chosen on all years before this one)

| Strategy | Settings | Times the pick changed |
|---|---|---|
| vol_target | target_vol=0.15 | 2 |
| asset_class_momentum | top_k=3, lookback_months=6 | 0 |
| low_volatility | top_k=10, vol_days=126 | 3 |
| trend_switch | sma_days=150 | 1 |
| near_52w_high | top_k=10 | 0 |
| trend_risk_parity | sma_days=200, vol_days=60 | 0 |
| breadth_timing | min_breadth=0.5 | 4 |
| low_vol_trend | top_k=10, vol_days=126 | 3 |
| ibs_reversion | entry_ibs=0.1 | 2 |
| sector_momentum | top_k=4, lookback_months=12 | 6 |
| bond_gold_trend | sma_days=150 | 0 |
| xs_momentum | top_k=10, lookback_months=6 | 0 |
| dual_momentum | lookback_months=6 | 0 |
| pullback_in_uptrend | low_days=10 | 0 |
| short_term_reversal | top_k=5, lookback_days=3 | 3 |
| turn_of_month | days_before=2, days_after=4 | 0 |
| rsi2_etf | entry_rsi=15.0 | 6 |
| vix_spike | spike_mult=1.25, hold_days=10 | 2 |

### The bot's collected signals, next-day close to close, 10 bp round trip
1,058 signal-days on 244 tickers, 2026-10-13 to 2026-12-18. Threshold picked on the first 60% of days (train), then tested on the rest. Excess = minus the average move of all signalled tickers that day.

| Rule | Threshold | Trades/day | Train bp/day (t) | Test bp/day (t) | Test excess bp/day (t) | Test hit rate | Test total |
|---|---|---|---|---|---|---|---|
| follow_signals | - | 27.1 | -31.2 (-1.13) | +14.8 (+0.39) | +20.0 (+0.27) | 50% | +2.2% |
| fade_signals | - | 27.1 | +11.2 (+0.41) | -34.8 (-0.93) | -29.5 (-1.56) | 50% | -5.6% |
| buy_only | 0.4 | 3.8 | -145.3 (-2.99) | +57.6 (+0.56) | +64.9 (+0.81) | 58% | +6.4% |
| strong_both | 0.2 | 11.9 | -47.7 (-1.43) | +50.7 (+1.20) | +56.0 (+0.76) | 56% | +8.2% |
| top_quintile_long | - | 5.8 | -114.8 (-2.02) | +15.9 (+0.28) | +21.2 (+0.49) | 38% | +2.2% |
| bottom_quintile_long | - | 5.1 | -95.9 (-1.28) | -48.0 (-0.84) | -42.8 (-1.67) | 56% | -7.8% |
| news_positive_long | 0.3 | 2.7 | -69.0 (-0.68) | +47.5 (+0.92) | +52.8 (+1.32) | 50% | +7.5% |
