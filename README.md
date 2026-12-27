# BlackBoxTrader

**A self-hosted algorithmic trading platform, and the research setup I built to test whether its strategies actually work.**

It scans US stocks, scores them with technical, statistical and news signals, and trades on its own through
the Alpaca brokerage API, with paper money by default. Around the trading engine sits a research setup:
five years of minute-level market data, a replay engine, walk-forward tests, and a live "shadow" ledger
that records 20 other strategies every evening without placing orders. A React dashboard shows every
method's record against the S&P 500.

The most important result is a negative one. Measured honestly, the bot's own day-trading signal has no
edge. Most of this project is the work of proving that, finding out why, and replacing guesswork with
methods that can be checked.

![Strategies page: paper accounts, growth compared with SPY, every method's record](docs/screenshots/strategies.png)

---

## At a glance

| | |
|---|---|
| **What it is** | Full-stack trading system: FastAPI backend, React dashboard, Alpaca brokerage integration, scheduled jobs, research scripts |
| **Built** | June to December 2026, about 80 commits, by one developer |
| **Size** | ~16,000 lines of Python service code (144 modules), ~3,800 lines of research scripts, ~5,200 lines of TypeScript, 475 unit tests |
| **Runs** | 24/7 on a home PC under PM2: trading bot, dashboard, and a nightly shadow-test job |
| **Money** | Paper (simulated) accounts only. Live trading requires typing `CONFIRM` and a config change |
| **Stack** | Python 3.13, FastAPI, SQLAlchemy (async), SQLite, APScheduler, pandas/NumPy, PyTorch (one research script), React 18 + TypeScript, Tailwind, TanStack Query, Recharts |

## What I built

### 1. A trading engine that runs on its own
- **Signal pipeline:** every few minutes during market hours it scores a watchlist plus S&P 500 and
  growth-stock picks. The score combines momentum, mean reversion, technical indicators, trend lines,
  intraday VWAP, opening-range breakout and relative volume, and headline sentiment.
- **Market regime detection:** the market is classified bull, neutral or bear from SPY's trend, VIX and
  market news. Each regime has its own factor weights, thresholds and position size.
- **Execution through Alpaca:**
  - Day trades go in as bracket orders (entry, stop and target together).
  - Every other entry places its stop in the same order as the buy.
  - The bot respects the pattern-day-trader rule and closes all day trades by 15:50 ET.
- **Nightly self-learning:** each night the bot re-weights its factors. It only acts on evidence that holds
  up day by day across stocks, with split-half agreement, and has guards against false learning.

### 2. Risk controls that assume things will go wrong
- **Circuit breaker:** trips on a daily loss limit, a drawdown from peak, a 3% SPY crash, or a manual kill
  switch. When tripped it can sell everything. Its state is saved to disk, so it survives restarts.
- **Risk guard (every 30 seconds):** enforces a hard per-position stop and puts a stop on any position
  found without one. It was added after a post-mortem showed the broker had silently rejected some stop
  orders.
- **Exposure caps:** a gross exposure cap, a position cap, and a 1% risk budget per trade.
- **The risk-managed blend:** a second strategy on its own account, halted automatically after a 5.4% drop
  from its high.

### 3. A research platform built to catch self-deception
- **Intraday replay engine** over five years of 5-minute bars for 537 stocks, with a development/holdout
  split and transaction costs.
- **Walk-forward lab:**
  - 18 portfolio strategies, each traded year by year with settings chosen only from earlier years.
  - Pass rules were written down before the first run on real prices.
  - Tests check that no strategy can see future bars.
- **Shadow ledger:**
  - Every evening, 20 strategies record what they would hold. Decisions are written once and never
    recomputed, so the forward record can't be flattered by hindsight.
  - Each strategy is scored next day with real prices.
- **News study:** a headline-reaction model trained from scratch (TF-IDF + logistic regression, and a
  small PyTorch network) on 75,000 headline-stock pairs, evaluated month by month.
- **The [notebook strategy](notebooks/risk_managed_blend.ipynb) as live code:**
  - A three-sleeve research notebook ported 1:1 into a live engine.
  - Its unit tests pin the port to the notebook's maths.
  - A live replay matched the backtest engine exactly on three test days.

### 4. A dashboard that shows the truth
- **Strategies page:** every method on one screen (both paper accounts, 20 shadow strategies, SPY). Each
  shows its total return, return against SPY over the same days, worst drop, and what its research
  predicted. A record bar fills toward the ~6 months needed to judge.
- **Other pages:**
  - Day-trade journal with fill-level P&L
  - Circuit-breaker panel
  - Market-bias view
  - News feed
  - Backtest runner
  - Settings page that edits risk limits live

## What the data showed

| Question | How it was tested | Result |
|---|---|---|
| Does the bot's day-trading signal make money? | Replay of the live rules, 534 stocks, 2022-2026, with costs and a holdout period | **No.** It lost money in every year: -1.7 bps/day in development, -2.8 bps/day in holdout. No stop or target variant fixed it. |
| How did the live paper account do? | Alpaca account history, Jun 22 - Dec 24, 2026 | **-7.2%**, against SPY at -0.3% over the same 131 days. 141 day trades, 45% won. |
| Can a model filter out the bad trades? | Gradient-boosted "should I take this trade" model, gated on the holdout | It improved the holdout slightly but **failed the significance test**, so it isn't used. |
| Do news headlines predict price moves? | 75,534 headline-stock rows, walk-forward month by month, three time horizons | **No.** AUC about 0.50 for both models and the rule score. |
| Does economy-wide news help time the market? | Fed news-sentiment index, policy uncertainty, jobless claims and credit spreads, 2011-2026, rules committed before the run | **No.** None of 6 strategies beat a static stock/bond mix with the same average exposure, and news did not lead the indicators. [Study](docs/macro_news_study.md) |
| Does a stocks-in-play breakout work? | Backtested on 5-minute bars, then re-checked on 1-minute bars | It passed on 5-minute bars and **lost money on 1-minute bars**: the tight stop is hit before the target more often than 5-minute bars show. |
| Do classic portfolio strategies hold up? | Walk-forward 2011-2026, settings chosen on past years only, costs tripled as a stress test | **13 of 18 passed**, mostly with smaller drawdowns than the market. **None beat holding SPY** (13.4%/yr, Sharpe 0.85). |
| Does the three-sleeve blend from the notebook work? | Backtest 2018-2026 after costs | **8.6%/yr, Sharpe 1.37, worst drop -5.1%**, against SPY's 14.1%/yr, Sharpe 0.80, worst drop -33.8%. It is now running on its own paper account to build a forward record. |

Full walk-forward tables: [docs/walk_forward_results.md](docs/walk_forward_results.md). The pass rule, fixed in
advance: [docs/walk_forward_lab.md](docs/walk_forward_lab.md).

## Every strategy I tested, and how it did

Four groups of strategies were tested, in the order I built them. All results include trading costs.

### 1. Day-trading ideas (5-minute replay, 534 stocks, 2022-2026)

Each idea was developed on 2022-2024 and then judged once on 2025-2026 (the holdout), which it had never
seen. To reach live trading it had to clear a t-statistic of 2 on the holdout.

| Idea | What it does | Result |
|---|---|---|
| The bot's own signal | Momentum, mean reversion, indicators, VWAP, opening range, relative volume and news, combined into one score | **Rejected.** Lost money in every year: -1.7 bps/day in development, -2.8 in holdout. No stop or target variant fixed it |
| Trade filter model | Gradient-boosted model that skips trades it expects to lose | **Rejected.** A slight holdout improvement that failed the significance test |
| Headline sentiment | Rules, logistic regression and a small neural network on 75,000 headline-stock pairs | **Rejected.** AUC about 0.50, no better than a coin flip |
| Volatility bands | Trade only calm stocks, or only wild ones | **Rejected.** Wins and losses grew together; no band was reliably profitable |
| SPY last-half-hour momentum | Follow the day's direction into the close | **Rejected.** Right 48-49% of the time |
| Stocks-in-play breakout | Opening-range breakout on the day's most active stocks | **Rejected.** Profitable on 5-minute bars, lost money on 1-minute bars |
| Shorting in bear markets | Short entries when the market regime is bearish | **Rejected.** Past gains came only from the market falling, not from stock picking |

### 2. Published portfolio strategies (walk-forward lab, 2011-2026)

Eighteen daily strategies from published research. Each year's settings were chosen using earlier years
only. To pass, a strategy needed a Sharpe of at least 0.4, a profit at triple costs, a profit in both
halves of the period, and a profitable median setting. Over the same period, SPY returned 13.4% a year
(Sharpe 0.85, worst drop -32.0%).

| Strategy | What it does | Return/yr | Sharpe | Worst drop | Passed? |
|---|---|---|---|---|---|
| Volatility-targeted SPY | SPY sized to 15% yearly volatility, never leveraged | +10.4% | 0.84 | -19.8% | Yes |
| Asset-class momentum† | Top 3 of 8 asset-class ETFs by 6-month return | +9.0% | 0.84 | -19.6% | Yes |
| Low-volatility stocks | The 10 calmest large stocks, monthly | +10.5% | 0.83 | -25.0% | Yes |
| Stocks/bonds trend switch | SPY above its 150-day average, otherwise Treasuries | +9.6% | 0.78 | -31.5% | Yes |
| Near 52-week high | 10 large stocks closest to their 52-week high, in uptrends | +9.2% | 0.76 | -17.1% | Yes |
| Trend risk parity | 8 asset classes, each held above its average, sized by volatility | +3.8% | 0.74 | -7.8% | Yes |
| Breadth timing† | All large stocks while at least half are above their 200-day average | +8.2% | 0.70 | -27.4% | Yes |
| Low-vol with trend filter† | Low-volatility stocks, in cash when SPY is below its 200-day average | +6.8% | 0.68 | -15.4% | Yes |
| Index dip buying (IBS) | Index ETFs that close near the day's low in an uptrend | +4.4% | 0.66 | -15.4% | Yes |
| Sector momentum | The 4 strongest sector ETFs over 12 months | +8.3% | 0.64 | -20.2% | Yes |
| Bonds & gold trend† | TLT, IEF and GLD, each held above its 150-day average | +4.1% | 0.60 | -15.4% | Yes |
| Large-cap momentum | The 10 strongest large stocks over 6 months | +7.9% | 0.58 | -23.7% | Yes |
| Dual momentum | US or international stocks, or bonds when both lag | +6.7% | 0.55 | -31.0% | Yes |
| Pullback in uptrend | Buy a stock at a 10-day low while above its 200-day average | +5.4% | 0.52 | -16.3% | No: loses at triple costs |
| Short-term reversal | Buy the week's biggest losers among stocks in uptrends | +6.5% | 0.42 | -38.0% | No: loses at triple costs |
| Turn of the month | Hold SPY over the last and first days of each month | +3.2% | 0.39 | -22.3% | No: Sharpe below 0.4 |
| RSI(2) on index ETFs | Buy deeply oversold index ETFs in an uptrend | +1.8% | 0.32 | -16.1% | No: Sharpe below 0.4 |
| VIX spike | Buy SPY for 10 days after a jump in VIX | +0.1% | 0.06 | -42.1% | No: lost money in the second half |

† Added after the first run on real prices, and judged by the same rule.

**What this means:** 13 of 18 passed, and most lost less than the market in bad years. None beat simply
holding SPY over 2011-2026, a long bull market that punishes any time spent in cash. The 13 that passed
now run in the shadow ledger (below) to see whether they hold up going forward.

**Round two:** ten more published strategies (risk parity, minimum variance, canary momentum, sell in May,
residual momentum and others) were tested the same way, with rules fixed first. All ten made money, and none
beat a no-skill portfolio of the same assets on risk-adjusted return. On 1996-2004, years they had never seen, five
beat 60/40 (mostly by avoiding the dot-com crash), so the two sturdiest joined the shadow ledger. [Results](docs/strategy_round_two.md)

### 3. Shadow strategies (backtest 2022-2026, then a live forward record)

Five simple strategies, fixed in advance from the research literature. Each was backtested on the
replay's stocks, then run every evening since Dec 18, 2026, without placing orders. Development is
2022-2024; the holdout is 2025-2026.

| Strategy | What it does | Development return/yr (Sharpe) | Holdout return/yr (Sharpe) | Passed t ≥ 2? |
|---|---|---|---|---|
| SPY buy & hold | The benchmark | +10.1% (0.58) | +18.5% (1.09) | Benchmark |
| SPY 200-day trend | SPY above its 200-day average, otherwise cash | +7.2% (0.64) | +12.7% (1.10) | No (t 1.46) |
| Weekly losers rebound | The 20 biggest 5-day losers, held a week | +18.8% (0.53) | +30.6% (0.92) | No (t 1.21) |
| 12-1 month momentum | The 20 strongest stocks of the past year, skipping the last month | +40.6% (1.31) | +72.1% (1.42) | No (t 1.89) |
| Post-news drift | Stocks that jumped 4%+ beyond SPY on 3x volume, held 20 days | +18.5% (0.71) | +16.1% (0.84) | No (t 1.11) |

None cleared the significance bar. Momentum came closest, but these numbers are inflated: the stock
list is today's companies, so stocks that later collapsed are missing from the history (survivorship
bias). That is why these strategies are judged on the forward record, which has no such bias. The
forward record is a few sessions old, too short to judge; the Strategies page tracks it daily, together
with the 13 walk-forward passers and two round-two strategies worth watching.

### 4. The risk-managed blend (live on its own paper account)

Three sleeves from the [research notebook](notebooks/risk_managed_blend.ipynb). Each month, capital is
split between them in inverse proportion to their recent volatility:

- **Noise breakout:** day-trades SPY and QQQ when price leaves a "noise band" around the open; always
  flat at the close.
- **Volatility-managed S&P 500:** holds more of the index when markets are calm, less when they are
  turbulent.
- **Market-neutral momentum:** each month, buys the top 10% and shorts the bottom 10% of the 1,000 most
  traded US stocks by 12-1 month return.

**Backtest, 2018-2026, after costs:** 8.6% a year, Sharpe 1.37, worst drop -5.1%. SPY over the same years:
14.1% a year, Sharpe 0.80, worst drop -33.8%. This result is in-sample, so the blend now trades its own
paper account to build an honest forward record. It halts automatically after a 5.4% drop from its high.

**Idle cash (optional, `BLEND_CASH_SWEEP`):** about three quarters of the blend's equity sits in cash overnight. Holding
it in a T-bill fund lifts the same backtest to 10.6% a year, Sharpe 1.67, worst drop -4.4%. The gain is interest, not
trading skill, so it shrinks when short-term rates fall.

### Bugs that only measurement found
- **Volume data:** Yahoo's 5-minute volume on liquid stocks was inflated 6-14x. That made 65% of readings look
  like unusual activity, against 12% with real volume. Relative volume is now computed from Alpaca, by time
  of day.
- **Missing stops:** the broker rejected stop orders placed next to an open entry ("potential wash trade"),
  leaving positions without stops. The fix submits entry and stop as one order, and the risk guard covers
  any position that still lacks one.
- **P&L records:** the trade journal recorded quotes instead of fills, which understated losses by about
  $18 a trade. It now records Alpaca's fill prices.
- **The learner:** it compared against the previous close, which let it see the future, and it counted
  repeat samples about 20 times. Both were fixed with tests.
- **A pandas 3 change:** `stack()` stopped dropping missing values, so one strategy quietly picked stocks
  alphabetically.
- **Month-end detection:** the newest bar always counted as a month-end, which would have made monthly
  strategies trade every day when run live.

## Data the project produces

The system writes everything it does to disk, so every claim above can be traced to data.

**In this repository** (`data/training/`, exported from the database by a git pre-push hook):

| File | Rows | What each row is |
|---|---|---|
| `day_trade.jsonl` | 142 | One completed day trade: entry and exit times and fill prices, stop and target, exit reason (stop, target, end of day), P&L, market regime, and a snapshot of every signal component at entry |
| `signal_outcome.jsonl` | 176 | A signal and what the price did afterwards: direction, scores, entry and exit price, whether it was right |
| `llm_training_sample.jsonl` | 44,861 | Instruction/response pairs for fine-tuning a local LLM, labelled by what actually happened, with a quality score |
| `learned_state.json` | - | The nightly learner's current weights and day-trade settings, plus a dated log of every change and the evidence behind it |

**Generated locally** (git-ignored because of size or because it is runtime state):

| Dataset | Size | Contents |
|---|---|---|
| Trading database (`backend/blackbox.db`, SQLite) | ~1 GB | 597,000 scored signals with every component, 424,000 position snapshots, 277 orders, 142 journaled day trades, 3,500 learner parameter changes, 2,100 learner events |
| Intraday replay set | 1.2 GB | 5-minute bars for 537 stocks (2022-2026), 1-minute bars for each day's most active stocks (1,235 sessions), daily bars since 2020, VIX |
| News dataset | 41 MB | Alpaca news archive (~2,100 headlines a day since Apr 2026) and 75,534 headline-stock rows with later returns at 30 minutes, at the close and pre-open |
| Blend data | 268 MB | Daily bars for 5,513 US common stocks, SPY/QQQ minute bars, backtest returns and weights |
| Shadow ledger (`data/shadow/shadow.db`) | small | Every strategy's decided holdings per day (written once), daily returns, and the bot account's daily return beside them |
| Economic calendar | small | Fed, CPI, jobs, GDP and PCE release times through Dec 2027, used by the event filter |
| Runtime state | small | Circuit-breaker state, blend state and order journal, settings saved from the dashboard |

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        A[Alpaca market data<br/>bars, quotes, news]
        Y[Yahoo Finance<br/>history]
        R[RSS feeds<br/>macro news]
    end
    subgraph Backend [FastAPI backend + APScheduler]
        Q[quant_engine<br/>factors, indicators]
        N[nlp_engine<br/>headline rules, tags]
        S[strategy<br/>market regime]
        C[signal combiner]
        F[entry filters<br/>events, earnings, red flags]
        X[executor + risk manager<br/>sizing, stops, breaker]
        L[nightly learner]
        B[risk-managed blend<br/>own account]
        P[progress API]
    end
    subgraph Storage
        D[(SQLite<br/>signals, trades)]
        SH[(shadow ledger)]
        PQ[(parquet caches)]
    end
    UI[React dashboard]
    BR[Alpaca brokerage<br/>paper accounts]
    SHJ[shadow job<br/>5 pm ET weekdays]

    A --> Q & N & B
    Y --> Q
    R --> N
    Q & N & S --> C --> F --> X --> BR
    B --> BR
    X --> D
    D --> L --> C
    SHJ --> SH
    A --> SHJ
    D & SH & BR --> P --> UI
```

## How I kept the results honest
- **No look-ahead.** Indicators are causal, and tests check that each strategy's weights up to a date don't
  change when later bars are removed. Orders decided at a close fill at the next open.
- **Costs are always on.** 5 bps per side, re-run at triple cost on the same picks.
- **Fixed rules before results.** The walk-forward pass rule was committed before any run on real prices.
  Strategies added after seeing results are marked as such.
- **Development/holdout splits and significance gates.** A replay change must clear a t-statistic of 2 on
  the holdout before it may touch live trading, and a walk-forward pass can't rest on one lucky setting: the
  median setting of each strategy's grid must also be profitable.
- **Forward testing that can't be edited.** Shadow decisions are stored when they are made, before the
  next day's prices exist.
- **Survivorship bias is stated, not hidden.** The stock lists and their known bias are documented next to
  each result.

## Repository map

```
backend/app/
  api/v1/            REST endpoints (portfolio, signals, orders, day trading, blend, progress, settings...)
  services/
    quant_engine/    momentum, mean reversion, technical, intraday, indicators, signal combiner
    nlp_engine/      headline sentiment rules, tagging, news model
    strategy/        bull / neutral / bear market regime and its weight profiles
    trading_engine/  Alpaca broker, executor, day-trade journal
    risk_manager/    position sizing, circuit breaker
    adaptive/        nightly learner
    filters/         event, earnings, red-flag, news-shock and breadth entry filters
    backtester/      daily engine, intraday replay, walk-forward lab, portfolio strategies
    blend/           the three-sleeve portfolio, ported from the notebook
    progress.py      every method's record for the Strategies page
  tasks/             scheduled jobs (scan, flatten, risk guard, reconcile)
backend/tests/unit/  475 tests
frontend/src/        React + TypeScript dashboard (pages, components, API clients)
scripts/             research and operations (replay, walk-forward, shadow, news model, data download)
notebooks/           the research notebook behind the blend
docs/                user guide, walk-forward method and results, screenshots
data/training/       learning data exported from the database
.github/workflows/   CI: strategy backtests and the walk-forward lab on real prices
```

## Running it

```bash
cp .env.example backend/.env        # add free Alpaca paper-trading keys
cd backend && pip install -e ".[dev]" && alembic upgrade head
cd ../frontend && npm install
cd .. && python scripts/run_dev.py  # backend on :8000, dashboard on :5173
```

Tests: `cd backend && pytest`. Installation, configuration, PM2, every setting and the research scripts are
covered in the **[user guide](docs/USER_GUIDE.md)**.

## More screenshots

| Dashboard: signals | Dashboard: portfolio | Settings |
|---|---|---|
| ![Dashboard signals feed](docs/screenshots/dashboard-signals.png) | ![Dashboard portfolio](docs/screenshots/dashboard-portfolio.png) | ![Settings page](docs/screenshots/settings.png) |

---

*A personal project, not financial advice. It trades simulated money by default; past or simulated results
don't predict future returns.* Licensed under the [MIT License](LICENSE).
