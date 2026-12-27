# BlackBoxTrader

**A self-hosted algorithmic trading platform, and the research setup I built to test whether its strategies actually work.**

It scans US stocks, scores them with technical, statistical and news signals, and trades on its own through
the Alpaca brokerage API, with paper money by default. Around the trading engine sits a research setup:
five years of minute-level market data, a replay engine, walk-forward tests, and a live "shadow" ledger
that records 18 other strategies every evening without placing orders. A React dashboard shows every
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
| **Size** | ~16,000 lines of Python service code (144 modules), ~3,800 lines of research scripts, ~5,200 lines of TypeScript, 433 unit tests |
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
  - Every evening, 18 strategies record what they would hold. Decisions are written once and never
    recomputed, so the forward record can't be flattered by hindsight.
  - Each strategy is scored next day with real prices.
- **News study:** a headline-reaction model trained from scratch (TF-IDF + logistic regression, and a
  small PyTorch network) on 75,000 headline-stock pairs, evaluated month by month.
- **The [notebook strategy](notebooks/risk_managed_blend.ipynb) as live code:**
  - A three-sleeve research notebook ported 1:1 into a live engine.
  - Its unit tests pin the port to the notebook's maths.
  - A live replay matched the backtest engine exactly on three test days.

### 4. A dashboard that shows the truth
- **Strategies page:** every method on one screen (both paper accounts, 18 shadow strategies, SPY). Each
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
| Does a stocks-in-play breakout work? | Backtested on 5-minute bars, then re-checked on 1-minute bars | It passed on 5-minute bars and **lost money on 1-minute bars**: the tight stop is hit before the target more often than 5-minute bars show. |
| Do classic portfolio strategies hold up? | Walk-forward 2011-2026, settings chosen on past years only, costs tripled as a stress test | **13 of 18 passed**, mostly with smaller drawdowns than the market. **None beat holding SPY** (13.4%/yr, Sharpe 0.85). |
| Does the three-sleeve blend from the notebook work? | Backtest 2018-2026 after costs | **8.6%/yr, Sharpe 1.37, worst drop -5.1%**, against SPY's 14.1%/yr, Sharpe 0.80, worst drop -33.8%. It is now running on its own paper account to build a forward record. |

Full walk-forward tables: [docs/walk_forward_results.md](docs/walk_forward_results.md). The pass rule, fixed in
advance: [docs/walk_forward_lab.md](docs/walk_forward_lab.md).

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
backend/tests/unit/  433 tests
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
