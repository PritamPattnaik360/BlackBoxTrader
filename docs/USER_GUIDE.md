# BlackBoxTrader user guide

How to install, run and operate BlackBoxTrader. For what the project is and what it found, see the [README](../README.md).

BlackBoxTrader is a self-hosted, full-stack algorithmic trading platform. It scans a watchlist of stocks, generates buy/sell signals from a blend of technical, quantitative, and news/sentiment analysis, sizes and manages risk on positions, and can trade autonomously (paper or live) through Alpaca Markets. A React dashboard exposes signals, positions, orders, backtests, and an AI advisor chat for the whole system.

> ⚠️ **Disclaimer:** This is a personal/educational project, not financial advice. Algorithmic trading carries real financial risk. Always start with `TRADING_MODE=paper` and understand the code before ever pointing it at a live account. The author and contributors are not responsible for any financial losses incurred using this software.

> **Trading involves risk.** Live trading is disabled by default (`TRADING_MODE=paper`). Only switch to `live` once you've tested thoroughly with paper trading and understand the risk settings described below.

## How it works

```
┌─────────────┐      ┌──────────────────────────────────────────────┐      ┌────────────┐
│  Market data│      │                  Backend (FastAPI)            │      │  Frontend  │
│  - Alpaca   │─────▶│  quant_engine  → technical/momentum/mean-rev  │◀────▶│  (React +  │
│  - yfinance │      │  nlp_engine    → news + rule-based sentiment   │      │  Vite)     │
│  - News/    │      │  signal_combiner → weighted composite signal  │      │            │
│    Reddit   │      │  risk_manager  → position sizing, stop-loss,  │      │  Dashboard │
└─────────────┘      │                  drawdown/loss halts          │      │  Signals   │
                     │  trading_engine → order execution (Alpaca)    │      │  Portfolio │
                     │  adaptive      → learns from trade outcomes,  │      │  Orders    │
                     │                  tunes signal weights/regime  │      │  Backtest  │
                     │  advisor       → local LLM (Ollama) chat/Q&A  │      │  Settings  │
                     │  backtester    → vectorbt-based strategy test │      │  AI Advisor│
                     └──────────────────────────────────────────────┘      └────────────┘
```

## Features

- **Sentiment analysis** — built-in rules score news headlines (word lists, negation, hedges, event tags); no model download, nothing leaves your machine
- **Quantitative signal & backtesting engine** — pandas/numpy-based strategy simulation
- **Risk management** — configurable per-trade risk %, max position size, drawdown/daily-loss halts
- **Broker integration** — Alpaca Markets for both paper and live trading (same API, one config flag apart)
- **Adaptive/autonomous trading loop** with a dashboard to monitor signals, positions, and orders in real time
- **React + TypeScript frontend** with live charts, portfolio view, and a "type CONFIRM" safety modal before enabling live trading

## Screenshots

| Dashboard — live signals | Dashboard — portfolio | Settings — autopilot & weights |
|---|---|---|
| ![Dashboard signals feed](screenshots/dashboard-signals.png) | ![Dashboard portfolio value and positions](screenshots/dashboard-portfolio.png) | ![Settings page with autopilot toggle and model weights](screenshots/settings.png) |

The autopilot bot scans the watchlist every 5 minutes during market hours, generates BUY/SELL/HOLD signals from a blended sentiment + quant model, and — when enabled — places paper trades automatically. Everything above is fake money via Alpaca's paper sandbox.

## Tech stack

| Layer     | Stack |
|-----------|-------|
| Backend   | Python 3.13, FastAPI, SQLAlchemy (async) + Alembic, APScheduler, `alpaca-py`, `yfinance`, `vectorbt`, `pandas`/`numpy`/`scipy`, `PyPortfolioOpt` |
| Frontend  | React 18 + TypeScript, Vite, Tailwind CSS, TanStack Query, Zustand, `lightweight-charts`, `recharts` |
| Database  | SQLite (default, zero-config) or PostgreSQL (`asyncpg`) |
| Cache     | In-memory (default) or Redis, for real-time price streaming |
| AI advisor| Ollama running locally (e.g. `llama3.2:3b`) — no cloud LLM key required |
| Process mgmt | PM2 (optional, via `ecosystem.config.js`) for running both services as background daemons |

## Prerequisites

- **Python 3.13+**
- **Node.js 18+** and npm
- A free **Alpaca Markets** account (paper trading keys are free)
- Optional: **Ollama** for the AI advisor chat
- Optional: free **NewsAPI** / **GNews** keys for news sentiment
- Optional: Redis (only needed for real-time WebSocket price streaming at scale)

## Getting started

### 1. Clone the repo

```bash
git clone https://github.com/<your-username>/BlackBoxTrader.git
cd BlackBoxTrader
```

### 2. Configure environment variables

```bash
cp .env.example backend/.env
```

Edit `backend/.env` and fill in at least your Alpaca paper-trading keys:

```
ALPACA_API_KEY=your_alpaca_api_key_here
ALPACA_SECRET_KEY=your_alpaca_secret_key_here
TRADING_MODE=paper
```

`TRADING_MODE=paper` is the safe default — leave it unless you know what you're doing. `USE_SQLITE=true` and `USE_REDIS=false` are the zero-install defaults; change only if you run Postgres/Redis yourself.

### 3. Backend setup

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS/Linux

pip install -e ".[dev]"

# Apply database migrations
alembic upgrade head
```

### 4. Frontend setup

```bash
cd frontend
npm install
```

### 5. News sentiment

Headlines come from Alpaca News (your Alpaca keys), topped up from NewsAPI/GNews (if keys are set) and free RSS feeds. They are scored by built-in rules in `backend/app/services/nlp_engine/sentiment.py` (financial word lists, negation, hedges) and tagged by `headline_tags.py` (red flags such as offerings or investigations, earnings beats/misses, macro topics). No model download is needed. `python scripts/compare_sentiment.py` (run from `backend/`) compares the rules with older stored labels.

### 6. (Optional) AI advisor (local LLM)

Install Ollama, then pull a small model:

```bash
ollama pull llama3.2:3b
```

Ollama runs as a local service on `http://localhost:11434`. If it isn't running, the advisor chat just returns a friendly "Ollama is not running" message — the rest of the app is unaffected. You can later fine-tune a custom model on your own trade history with `python scripts/finetune_llm.py`.

### 7. Database migrations + seed data

```bash
python scripts/bootstrap.py
```

This applies Alembic migrations and seeds a default watchlist (`AAPL, MSFT, GOOGL, AMZN, NVDA`). The backend also auto-applies migrations and seeds a broader default watchlist on startup, so this step is optional but recommended for a clean first run.

## Running it

### Option A — one command (recommended for local dev)

```bash
python scripts/run_dev.py
```

Starts the backend (`uvicorn --reload`, port 8000) and frontend (`vite`, port 5173) together, and shuts both down cleanly on Ctrl+C.

### Option B — run each service manually

```bash
# Terminal 1 — backend
cd backend
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
# or: start.cmd  (Windows)

# Terminal 2 — frontend
cd frontend
npm run dev
# or: run.cmd  (Windows)
```

### Option C — PM2 (background services, e.g. for always-on paper trading)

```bash
npm install -g pm2
pm2 start ecosystem.config.js
pm2 save        # persist across reboots
pm2 logs        # tail backend.log / frontend.log
pm2 stop all
```

Handy PM2 commands:

| Command | What it does |
|---|---|
| `pm2 status` | Shows what's running |
| `pm2 logs blackbox-backend` | Live backend logs (also written to `logs/`) |
| `pm2 restart all` | Applies code changes (there's no auto-reload under PM2) |
| `pm2 stop all` | Stops both services |

Under PM2 the backend listens on port **8001** (the frontend dev server proxies `/api` there), so the API docs are at http://localhost:8001/docs and the health check at http://localhost:8001/health. Both services restart automatically if they crash.

**Start on login (Windows):** PM2 doesn't survive a reboot on its own. Register a logon task that runs `pm2 resurrect` (run `pm2 save` first):

```powershell
$pm2 = (Get-Command pm2.cmd).Source
Register-ScheduledTask -TaskName "BlackBoxTrader-pm2" `
  -Action (New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$pm2`" resurrect") `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)
```

Once running:

- **Frontend UI:** http://localhost:5173
- **Backend API + docs (Swagger):** http://localhost:8000/docs
- **Health check:** http://localhost:8000/health

## Trading modes

BlackBoxTrader defaults to **paper trading** (simulated money, real market data) and **dry-run execution** — signals are generated but no orders are placed until you explicitly enable execution.

To switch to live trading (real money), you must explicitly confirm via the API or the Settings page in the UI:

```
POST /api/v1/settings/mode
{ "mode": "live", "confirm": true }
```

The frontend requires typing `CONFIRM` in a modal before this takes effect. Do not enable live mode until you've backtested and understand your strategy's risk profile.

## Project structure

```
BlackBoxTrader/
├── backend/
│   ├── app/
│   │   ├── api/              # FastAPI routes (REST + WebSocket)
│   │   ├── core/             # config, security, shared utilities
│   │   ├── db/               # SQLAlchemy models & Alembic migrations
│   │   ├── models/           # ORM models
│   │   ├── services/
│   │   │   ├── adaptive/     # self-tuning strategy logic + nightly learner
│   │   │   ├── advisor/      # trade recommendations
│   │   │   ├── backtester/   # strategy backtesting engine
│   │   │   ├── blend/        # risk-managed three-strategy portfolio
│   │   │   ├── market_data/  # price/data feeds
│   │   │   ├── nlp_engine/   # news fetching, rule-based sentiment, headline tags
│   │   │   ├── quant_engine/ # signal generation
│   │   │   ├── risk_manager/ # position sizing & halts
│   │   │   ├── strategy/     # market bias (bull/neutral/bear) profiles
│   │   │   ├── trading_engine/# broker integration & order execution
│   │   │   └── universe/     # stock screener / candidate lists
│   │   └── tasks/            # scheduled jobs
│   └── tests/unit/
├── frontend/
│   └── src/
│       ├── api/              # API client
│       ├── components/       # feature-organized React components
│       ├── hooks/, store/, types/
│       └── pages/
├── data/
│   ├── training/              # learning data exported by the pre-push hook (tracked)
│   ├── cache/, models/        # price cache and model files (git-ignored)
│   └── *.json                 # runtime settings / breaker state (git-ignored)
├── docs/
│   ├── patches/               # proposed changes that were never applied
│   └── screenshots/
├── notebooks/                 # research notebooks (risk_managed_blend.ipynb)
├── scripts/                   # dev/setup scripts (run_dev.py, compare_sentiment.py, blend_backtest.py, ...)
├── logs/                      # PM2 logs (git-ignored)
└── ecosystem.config.js        # PM2 config for running as background services
```

## Running tests

```bash
cd backend
pytest
```

## Troubleshooting

- **"Migration failed" on startup** — usually harmless if tables already exist; check `backend/blackbox.db` was created and re-run `python scripts/bootstrap.py` if unsure.
- **No sentiment scores** — check the Alpaca keys in `backend/.env` (they also fetch news); NewsAPI/GNews keys are optional extras.
- **Advisor chat says Ollama isn't running** — install/start Ollama and `ollama pull llama3.2:3b`.
- **No live price updates** — live prices come from Alpaca's free IEX feed as 1-minute bars for the watchlist tickers, so they only move during market hours (and only when a trade prints). Redis is optional; without it the backend serves the latest bar from its in-memory cache. Check the backend log for `Alpaca stream started`.

## Optional: running as a background service (PM2)

For longer-running deployments, an included PM2 config runs both backend and frontend as managed services:

```bash
npm install -g pm2
pm2 start ecosystem.config.js
pm2 save
```

See [Option C](#option-c--pm2-background-services-eg-for-always-on-paper-trading) above for the day-to-day PM2 commands.

## Editing trading settings in the UI

**Settings → Trading settings** edits the day-trade entry rules (min score, min VWAP, last-entry time, day-trade-only, shorting), exit targets (stop distance, reward:risk), risk limits and circuit-breaker thresholds, and automation switches (auto-start, LLM signal, nightly learning). Values are validated against safe bounds, applied to the running bot immediately, and saved to `data/runtime_settings.json` (git-ignored), so they survive restarts and **override `backend/.env`**. Each row shows its default and a reset button; turning on shorting in live mode needs a typed confirmation. The **Day Trading** page shows the results visually: recent-results strip, session timeline, P&L per trade with a running total, a result distribution, and stop-to-target range bars.

## Short day trades (bear markets)

When the market bias is **bear**, the day-trade engine can **short** instead of only buying: a strong intraday breakdown (SELL signal, price well below VWAP, score at or below -`DAY_TRADE_MIN_SCORE`) opens a short with a bracket order — **stop above, take-profit below** — and it is covered by the 15:50 ET forced exit like every day trade. A BUY signal on a short position covers it. Shorts are journaled (with a SHORT tag) and their P&L is computed with the sign flipped.

Safety rails: `ENABLE_SHORT_DAY_TRADES` (default on), shorting real money is blocked unless `ALLOW_SHORT_LIVE=true`, the stock must be shortable and easy to borrow on Alpaca, the account must have shorting enabled, the PDT guard applies, and entries stop at `DAY_TRADE_ENTRY_CUTOFF`. Shorting is skipped when `ENABLE_OPTIONS_TRADING` is on (bearish views use puts there). Losses on a short are not capped by the price, only by the stop order, so start on paper. Bear-market shorting has **not** been backtested (recent data is bullish).

Exits (SELL on a long, BUY on a short) always close the **whole** position: open stop/bracket orders on the symbol are cancelled first, then it is liquidated at market. Only one scan runs at a time ("Scan Now" can't overlap the scheduled scan).

## Risk-managed blend (three-strategy portfolio)

A separate engine (`backend/app/services/blend/`) runs the portfolio from the research notebook `notebooks/risk_managed_blend.ipynb`. It splits capital between three strategies, each month in inverse proportion to their volatility over the past six months:

| Sleeve | What it does |
|---|---|
| Noise | Day-trades SPY and QQQ: long when price breaks above a "noise band" around the open, short below it, checked every 30 minutes, always flat by the close (market-on-close). Sized so a typical day moves ~1%, at most 2× capital. |
| Vol-managed S&P 500 | Holds `min(1.5, c / RV21)` × capital in the S&P 500 (through `VOO`, so it never nets against the SPY day trades), reset at each month-end. |
| Momentum | Each month-end, buys the top 10% and shorts the bottom 10% of the 1,000 most-traded US stocks by 12-1 month return, beta-neutral and scaled to 12% yearly volatility. Fills at the next close. |

The notebook reports 8.5% a year, 6.1% volatility, Sharpe 1.37 and a −5.2% worst fall from April 2018 to December 2026, versus −34% for SPY. Those results are **in-sample**, and costs are the main risk. The engine follows its paper-trading rule: it **closes everything and halts if equity falls 5.4% below its high** (`POST /api/v1/blend/resume` restarts it).

- **Own account.** The blend holds 100+ long and short stocks overnight, which the day-trade bot's 15:50 flatten, 15% hard stops and breaker would interfere with. Create a second Alpaca paper account and set `BLEND_ENABLED=true`, `BLEND_ALPACA_API_KEY`, `BLEND_ALPACA_SECRET_KEY` in `backend/.env` (see `.env.example`). `BLEND_DRY_RUN=true` logs the orders instead of sending them.
- **Starting.** On first start it prepares in the background (about 10 minutes of downloads), then opens all three sleeves at the next session's closing auction.
- **Watching it.** `GET /api/v1/blend/status` (weights, pending rebalances, positions per sleeve, drawdown), `GET /api/v1/blend/orders` (every order with the price it was sized from; after 3 months check that costs are at most 1.5 bp for ETFs and 7.5 bp for stocks), `POST /api/v1/blend/halt`.
- **Idle cash.** `BLEND_CASH_SWEEP=true` holds the account's idle cash in a T-bill ETF (`BLEND_CASH_ETF`, default SGOV), adjusted once each morning after the first rebalance. Off by default. Rules: `backend/app/services/blend/sweep.py`; evidence: `scripts/research_cash_sweep.py`.
- **Backtest.** `cd backend; python ../scripts/blend_backtest.py` runs the same code over 2016 onward on Alpaca data (first run downloads ~25 minutes, cached in `data/cache/blend/`).

## Market indicators and indicator strategies

`backend/app/services/quant_engine/indicators.py` is a pandas/numpy indicator library: SMA/EMA, MACD,
ADX with +DI/-DI, Supertrend, Donchian and Keltner channels, RSI, stochastic, Williams %R, CCI, ROC,
ATR, Bollinger bands, OBV, MFI, Chaikin Money Flow, rolling VWAP and relative volume. Every indicator is
causal (a value uses only bars up to that day), which the tests check. `indicators.features(df)` returns
all of them as one DataFrame.

**Live:** `indicator_signal.py` turns the ones the older factors don't use (highs, lows and volume) into one
score from -1 to +1: 45% trend (ADX-gated +DI/-DI and Supertrend), 35% money flow (CMF, MFI, OBV slope) and
20% oscillators read contrarian (stochastic, CCI; a dip against the trend counts half). The signal combiner
gives it `INDICATOR_SIGNAL_WEIGHT` of the blend and scales the bias profile's other weights to
fit. It is **off by default (0)** until it passes an out-of-sample test; 0.12 was the first proposed share. Its parts are saved in each signal's components (`indicators`,
`ind_adx`, `ind_cmf`, ...).

**Backtests:** these daily strategies use the library, beside the older ones:

| Strategy | Idea |
|---|---|
| `trend_adx_supertrend` | Supertrend up + ADX ≥ 20 + above the 200-day EMA; exit on a Supertrend flip or 3.5 ATR stop |
| `donchian_breakout` | Close above the prior 55-day high on 1.2x volume with ADX rising; exit below the 20-day low or 2.5 ATR stop |
| `rsi2_reversion` | RSI(2) < 10 flush (lower Bollinger band or MFI < 30) above the 200-day SMA; exit above the 5-day SMA, 10 days, or 3 ATR stop |
| `macd_volume` | MACD cross up confirmed by CMF > 0 and OBV above its EMA; exit on a cross down with CMF < 0, or 3 ATR stop |
| `indicator_ensemble` | The live indicator factor traded alone: score ≥ 0.30 to buy, ≤ -0.10 to exit |
| `regime_indicators` | `regime_adaptive` with the indicator factor as an entry filter (≥ 0) and early exit (≤ -0.25) |
| `calm_trend` | 50-day EMA over the 200-day SMA while ATR% is below its 1-year median; exit on a trend break, ATR% > 1.5x median, or 4 ATR stop |
| `obv_breakout` | OBV at a new 50-day high with price within 3% of its own, above the 200-day SMA; exit below EMA20 with OBV weakening, or 3 ATR stop |
| `absolute_momentum` | 12-1 month return > 0 above the 200-day SMA; exit at < -2% or 3% under the SMA, or 4 ATR stop |
| `high_52w` | Within 2% of the 52-week high, 6-month return > 0, CMF > 0; exit below the 50-day SMA or 3 ATR stop |
| `keltner_trend` | Close over the upper Keltner band with ADX ≥ 25 and +DI > -DI; exit below EMA20 or 3 ATR stop |
| `squeeze_breakout` | Bollinger width at a 6-month low, then a close over the upper band with CMF > 0; exit below the middle band |
| `trend_pullback` | Stochastic turning up through 20 in a strong uptrend; exit below EMA50 or 3 ATR stop |
| `strategy_vote` | The live strategies factor traded alone: long while 2+ of the five live strategies hold |
| `buy_and_hold` | Benchmark |

**Live strategies:** `strategy_signals.py` replays the five strategies in `LIVE_STRATEGIES` (default
`calm_trend,obv_breakout,absolute_momentum,high_52w,keltner_trend`, the five that were profitable in all three
real-price backtests: 2018 to today and the 2022 bear market on the default 15 tickers, and 2018 to today on 15
other stocks) over each stock's daily history, with their stops, and each votes on the latest bar: fresh entry
+1, holding +0.5, flat 0, fresh exit -1. The average gets `STRATEGY_SIGNAL_WEIGHT` of the blend, **off by
default (0)**: the five were chosen on the same backtests that judged them, so those results flatter them. The votes are saved in each signal's components (`strategies`, `strategy_votes`). It only changes
the score: order sizing, stops and paper/live mode stay as configured. With `DAY_TRADE_ONLY=true` (the default)
positions still close the same day, so these multi-day strategies only shift which stocks the bot buys.

Daily backtests now fill a signal seen at the close at the **next open**, charge 5 bp per side, and apply each
strategy's ATR trailing stop and time stop; pass `{"fill": "close"}` in params for the old same-close fills.
To compare them all on the same tickers and dates:

```bash
cd backend
python ../scripts/compare_strategies.py                                   # 15 large caps + SPY, 2018 to today
python ../scripts/compare_strategies.py --tickers AAPL,NVDA --start 2020-01-01
python ../scripts/compare_strategies.py --synthetic 20                    # offline check on made-up prices
```

## News, events and alerts

Everything here uses built-in rules and keyless or existing data sources. There is no outside model.

- **Market news monitor.** Every 5 minutes on weekdays 07:00-16:30 ET it reads market and economy headlines from Google News and CNBC RSS feeds plus Alpaca's news feed. It scores them with the built-in rules and gives a market mood from -1 to +1. A **news shock** is a burst of strongly negative economy headlines. The dashboard's **Market news** panel shows the mood, the headlines moving it, the day's economic releases and upcoming earnings.
- **Entry filters** check every new day trade and short (exits are never filtered). Each has a mode on the Settings page:
  - **Off**: not checked.
  - **Log only** (the default): the trade still happens, and the journal records what the filter flagged.
  - **Enforce**: the trade is skipped.

  The filters:

  | Filter | Flags |
  |---|---|
  | Economic releases | the open to 10:30 ET after an 8:30 CPI, jobs or GDP report; around releases during the session; from 13:30 ET on Fed decision days (dates in `data/events/econ_calendar.json`) |
  | Earnings day | a stock that reported since the last close or reports today (Yahoo dates, cached daily) |
  | Red-flag headlines | longs in a stock with a headline about an offering, bankruptcy, investigation, delisting, guidance cut, downgrade, FDA rejection, halt or fraud |
  | Market news shock | longs during a news shock |
  | SPY / breadth | longs while SPY is below its session VWAP, or under 40% of the universe is above its open |

  `NEWS_BIAS_MODE` does the same for one more vote in the bull/bear bias, from the market news mood.
- **Deciding what to enforce.** After a few weeks, run `cd backend; python ../scripts/filter_report.py`, or see the table on the Settings page. It compares the trades each filter flagged with the ones it didn't, and suggests **enforce** only when 20+ flagged trades lost money and did worse than the rest.
- **Pre-market gap scanner.** At 09:15 and 09:28 ET, up to 5 stocks trading 3%+ away from yesterday's close on pre-market volume (stocks with news ranked first) join the day-trade candidates. Every gate and filter still applies. Turn it off with `GAP_SCANNER_ENABLED=false`.
- **Email alerts.** Alerts are sent for:
  - a trade opened or closed;
  - the circuit breaker tripping;
  - a red-flag headline on a held stock;
  - a news shock;
  - the event calendar running out;
  - a day summary at 16:35 ET.

  Set `ALERT_EMAIL_ENABLED`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` and `ALERT_EMAIL_TO` in `backend/.env` (see `.env.example`; for Gmail, use an app password). Then press **Send test email** on the Settings page.
- **Keep the calendar current.** `data/events/econ_calendar.json` covers Fed, CPI, jobs, GDP and PCE dates to the end of 2027. Add the next year from the Fed, BLS and BEA schedules. The bot warns 30 days before the list runs out.

## Nightly self-learning

**Pattern learning.** Every new day trade stores a snapshot of its entry conditions (signal components, relative volume, VWAP score, VIX, market score). The nightly review breaks closed trades down by entry hour, score band, bias, side, ticker, RVOL and VIX (shown on the Day Trading page). A group needs 20+ trades to appear, and an entry hour is only blocked if it lost money in both the older 70% and the latest 30% of trades (at most 2 hours, re-checked nightly). It is switched off together with nightly learning (`LEARNING_ENABLED=false`).

Every weekday at 16:30 ET (`app/services/adaptive/daily_learner.py`) the bot reviews what actually happened and adjusts itself:

- **Algorithm weights** — each stored signal records the score of every algorithm (intraday, momentum, mean-reversion, technical, trend lines, news). Per market bias (bull/neutral/bear) and mode (daily/intraday) it measures how well each score ranked the forward return and shifts weight toward what worked. Limits: needs 60+ samples over 3+ days, max ±15% change per weight per day, never beyond 0.5×–2× the hand-set default.
- **Day-trade parameters** — stop distance, reward:risk and the minimum intraday score are tuned from the day-trade journal (needs 15+ closed trades over 3+ days, one 10% step per day, hard bounds).
- Results are saved to `data/training/learned_state.json` (committed by the pre-push hook) and logged as `daily_learning` events.

Controls: `GET /api/v1/adaptive/learned` (what it has learned), `POST /api/v1/adaptive/daily-learning?dry_run=true` (preview), `POST /api/v1/adaptive/learned/reset` (back to defaults), `LEARNING_ENABLED=false` (freeze).

## Training data in git

The bot's learning data (LLM training samples, signal outcomes, day-trade journal) lives in the git-ignored SQLite DB, so a `pre-push` hook (`.githooks/pre-push`) exports it to `data/training/*.jsonl` and commits it before each push. If the data changed, the hook makes the commit and stops the push once — run `git push` again to send it.

- Enable the hook once per clone: `git config core.hooksPath .githooks`
- Restore the data into a fresh database: `python scripts/sync_training_data.py import`
- Export by hand: `python scripts/sync_training_data.py export`
- Skip the hook for one push: `SKIP_TRAINING_SYNC=1 git push`

## Security note

`backend/.env` holds your real API keys/secrets and is git-ignored — never commit it. Use `.env.example` as the template. If you fork this repo, double-check `git status` before pushing to make sure no local `.env` file is accidentally staged.

## License

MIT — see [LICENSE](../LICENSE).
