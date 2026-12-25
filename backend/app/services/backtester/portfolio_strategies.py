"""
Candidate portfolio strategies for the walk-forward lab (backtester/walk_forward.py).

Each function takes a panel ({"open","high","low","close","volume"} DataFrames, plus an optional
"aux" DataFrame of non-traded series such as ^VIX) and returns target weights decided at each
close. All are long-only and use only data up to that close. Each comes with a small parameter
grid in CANDIDATES; the walk-forward picks among the grid using past years only.

They are deliberately different from the single-stock trend/breakout rules in
indicator_strategies.py: asset-class trend and rotation, cross-sectional ranking across a
universe, short-term mean reversion on index ETFs, volatility targeting and calendar effects.
They are written from the published versions of each idea, not tuned on this repo's data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from app.services.backtester.walk_forward import (
    Candidate, hold_between_rebalances, month_end_mask, rsi, sma, stateful_entries,
)

# ----------------------------------------------------------------------------------------------
# universes
# ----------------------------------------------------------------------------------------------

INDEX_ETFS = ["SPY", "QQQ", "IWM", "DIA"]
SECTOR_ETFS = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]       # SPDR sectors since 1998
ASSET_CLASS_ETFS = ["SPY", "EFA", "EEM", "TLT", "IEF", "GLD", "VNQ", "DBC"]
ETF_UNIVERSE = sorted(set(INDEX_ETFS + SECTOR_ETFS + ASSET_CLASS_ETFS))

# The largest US companies at the end of 2005 that still trade under the same ticker, picked by
# their 2005 size, not by how they did afterwards. This still drops the ones that disappeared
# (e.g. Wachovia, Time Warner, Merrill), so it is somewhat survivor-biased, but much less than a
# list of today's winners.
STOCKS_2005 = [
    "MSFT", "XOM", "GE", "C", "WMT", "PFE", "BAC", "JNJ", "INTC", "AIG", "IBM", "PG", "MO", "JPM",
    "CVX", "CSCO", "KO", "WFC", "VZ", "PEP", "HD", "T", "AMGN", "ORCL", "MRK", "COP", "QCOM", "ABT",
    "HPQ", "UPS", "SLB", "MMM", "BMY", "MCD", "DIS", "MDT", "UNH", "LLY", "AXP", "TXN", "LOW",
    "CMCSA", "USB", "MS", "GS", "AAPL", "GOOGL", "EBAY", "SBUX", "TGT",
]


def _cols(panel, names):
    return [c for c in names if c in panel["close"].columns]


def _zero(panel):
    return pd.DataFrame(0.0, index=panel["close"].index, columns=panel["close"].columns)


def _equal(mask: pd.DataFrame) -> pd.DataFrame:
    m = mask.fillna(False).astype(float)
    n = m.sum(axis=1)
    return m.div(n.where(n > 0, 1.0), axis=0)


def _momentum(close: pd.DataFrame, months: int, skip_months: int = 0) -> pd.DataFrame:
    days, skip = 21 * months, 21 * skip_months
    return close.shift(skip) / close.shift(days) - 1


# ----------------------------------------------------------------------------------------------
# asset-class / ETF strategies
# ----------------------------------------------------------------------------------------------

def trend_switch(panel, sma_days: int = 200, risk: str = "SPY", safe: str = "IEF"):
    """Faber-style: hold stocks while SPY's month-end close is above its N-day average, else bonds."""
    c = panel["close"]
    above = c[risk] > sma(c[[risk]], sma_days)[risk]
    w = _zero(panel)
    w[risk] = above.astype(float)
    w[safe] = (~above & sma(c[[risk]], sma_days)[risk].notna()).astype(float)
    return hold_between_rebalances(w, month_end_mask(c.index))


def dual_momentum(panel, lookback_months: int = 12):
    """Antonacci's GEM: US vs international stocks by trailing return; bonds when the winner is negative."""
    c = panel["close"]
    mom = _momentum(c[["SPY", "EFA", "IEF"]], lookback_months)
    w = _zero(panel)
    us_wins = mom["SPY"] >= mom["EFA"]
    winner = mom["SPY"].where(us_wins, mom["EFA"])
    risk_on = winner > mom["IEF"]                     # IEF's return stands in for T-bills
    ok = mom.notna().all(axis=1)
    w["SPY"] = (ok & risk_on & us_wins).astype(float)
    w["EFA"] = (ok & risk_on & ~us_wins).astype(float)
    w["IEF"] = (ok & ~risk_on).astype(float)
    return hold_between_rebalances(w, month_end_mask(c.index))


def sector_momentum(panel, top_k: int = 3, lookback_months: int = 6):
    """Monthly: the top-K SPDR sectors by trailing return, each only while above its 200-day average."""
    c = panel["close"][_cols(panel, SECTOR_ETFS)]
    mom = _momentum(c, lookback_months)
    rank = mom.rank(axis=1, ascending=False)
    pick = (rank <= top_k) & (c > sma(c, 200))
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k          # an unfilled slot stays in cash
    return hold_between_rebalances(w, month_end_mask(c.index))


def trend_risk_parity(panel, sma_days: int = 200, vol_days: int = 60):
    """Asset classes held while above their average, sized by inverse volatility (cash for the rest)."""
    c = panel["close"][_cols(panel, ASSET_CLASS_ETFS)]
    vol = c.pct_change().rolling(vol_days, min_periods=vol_days).std()
    on = (c > sma(c, sma_days)) & vol.notna()
    inv = (1 / vol).where(on, 0.0).fillna(0.0)
    all_inv = (1 / vol).where(vol.notna()).sum(axis=1)   # share of the *whole* set, so off assets stay cash
    w = _zero(panel)
    w[c.columns] = inv.div(all_inv.where(all_inv > 0, np.nan), axis=0).fillna(0.0)
    return hold_between_rebalances(w, month_end_mask(c.index))


def vol_target(panel, target_vol: float = 0.15, vol_days: int = 20, ticker: str = "SPY"):
    """Hold SPY at target_vol / recent realized vol (capped at 100%, no leverage), resized weekly."""
    c = panel["close"]
    rv = c[ticker].pct_change().rolling(vol_days, min_periods=vol_days).std() * np.sqrt(252)
    w = _zero(panel)
    w[ticker] = (target_vol / rv).clip(upper=1.0).fillna(0.0)
    weekly = pd.Series(c.index.dayofweek, index=c.index).diff().fillna(-1) < 0      # first day of each week
    return hold_between_rebalances(w, weekly | (w[ticker].diff().abs() > 0.25))


def ibs_reversion(panel, entry_ibs: float = 0.2):
    """Index ETFs: buy a close near the day's low (IBS < x) in an uptrend; sell when it closes above yesterday's high."""
    cols = _cols(panel, INDEX_ETFS)
    h, l, c = panel["high"][cols], panel["low"][cols], panel["close"][cols]
    ibs = (c - l) / (h - l).replace(0, np.nan)
    entry = (ibs < entry_ibs) & (c > sma(c, 200))
    exit_ = c > h.shift(1)
    held = stateful_entries(entry, exit_, max_hold=10)
    w = _zero(panel)
    w[cols] = held / len(cols)
    return w


def rsi2_etf(panel, entry_rsi: float = 10.0):
    """Connors RSI(2) on index ETFs: buy oversold above the 200-day average, sell above the 5-day average."""
    cols = _cols(panel, INDEX_ETFS)
    c = panel["close"][cols]
    entry = (rsi(c, 2) < entry_rsi) & (c > sma(c, 200))
    exit_ = c > sma(c, 5)
    held = stateful_entries(entry, exit_, max_hold=10)
    w = _zero(panel)
    w[cols] = held / len(cols)
    return w


def turn_of_month(panel, days_before: int = 1, days_after: int = 3, ticker: str = "SPY"):
    """
    Hold SPY over the turn of the month. Entering at the open of the last `days_before` trading days
    means deciding at the close of the day before; exits after the `days_after`-th day of the new month.
    """
    c = panel["close"]
    idx = c.index
    month = pd.Series(idx.to_period("M"), index=idx)
    pos_in_month = month.groupby(month).cumcount() + 1                      # 1 = first trading day
    from_end = month.groupby(month).cumcount(ascending=False) + 1           # 1 = last trading day
    hold_day = (from_end <= days_before) | (pos_in_month <= days_after)     # days we want to be in
    w = _zero(panel)
    w[ticker] = hold_day.shift(-1).fillna(False).astype(float)              # decide at the prior close
    return w


def vix_spike(panel, spike_mult: float = 1.25, hold_days: int = 10, ticker: str = "SPY"):
    """Buy SPY after VIX jumps well above its 10-day average (fear spikes tend to mean-revert)."""
    if "aux" not in panel or "^VIX" not in panel["aux"].columns:
        return _zero(panel)
    vix = panel["aux"]["^VIX"].reindex(panel["close"].index).ffill()
    entry = (vix > spike_mult * vix.rolling(10, min_periods=10).mean()).to_frame(ticker)
    never = pd.DataFrame(False, index=entry.index, columns=[ticker])
    held = stateful_entries(entry, never, max_hold=hold_days)
    w = _zero(panel)
    w[ticker] = held[ticker]
    return w


# ----------------------------------------------------------------------------------------------
# stock-universe strategies
# ----------------------------------------------------------------------------------------------

def _market_on(panel, index_panel_close: pd.Series | None, sma_days: int = 200) -> pd.Series:
    if index_panel_close is None:
        return pd.Series(True, index=panel["close"].index)
    return (index_panel_close > index_panel_close.rolling(sma_days, min_periods=sma_days).mean()).reindex(
        panel["close"].index).fillna(False)


def _spy(panel):
    aux = panel.get("aux")
    return aux["SPY"] if aux is not None and "SPY" in aux.columns else None


def xs_momentum(panel, top_k: int = 10, lookback_months: int = 12):
    """Monthly: the K stocks with the best 12-1 month return, each above its 200-day average, only while SPY is too."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    mom = _momentum(c, lookback_months, skip_months=1)
    rank = mom.rank(axis=1, ascending=False)
    pick = (rank <= top_k) & (c > sma(c, 200)) & mom.notna()
    pick = pick & _market_on(panel, _spy(panel)).values[:, None]
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k
    return hold_between_rebalances(w, month_end_mask(c.index))


def low_volatility(panel, top_k: int = 10, vol_days: int = 126):
    """Monthly: the K least volatile stocks, equal weight (the low-volatility anomaly)."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    vol = c.pct_change().rolling(vol_days, min_periods=vol_days).std()
    pick = (vol.rank(axis=1, ascending=True) <= top_k) & vol.notna()
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k
    return hold_between_rebalances(w, month_end_mask(c.index))


def short_term_reversal(panel, top_k: int = 5, lookback_days: int = 5):
    """Weekly: buy the K worst losers of the last week among stocks in a long-term uptrend; hold a week."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    ret = c / c.shift(lookback_days) - 1
    eligible = (c > sma(c, 200)) & ret.notna()
    rank = ret.where(eligible).rank(axis=1, ascending=True)
    pick = rank <= top_k
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k
    weekly = pd.Series(np.arange(len(c)) % 5 == 4, index=c.index)
    return hold_between_rebalances(w, weekly)


def pullback_in_uptrend(panel, low_days: int = 10, slots: int = 10):
    """Per stock: buy a close at an N-day low while above the 200-day average; sell on a close above yesterday's high."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    h = panel["high"][c.columns]
    entry = (c <= c.rolling(low_days, min_periods=low_days).min()) & (c > sma(c, 200))
    exit_ = c > h.shift(1)
    held = stateful_entries(entry, exit_, max_hold=10)
    w = _zero(panel)
    n = held.sum(axis=1)
    w[c.columns] = held.div(np.maximum(n, slots), axis=0)            # 1/slots each, scaled down if more fire
    return w


def near_52w_high(panel, top_k: int = 10):
    """Monthly: the K stocks closest to their 52-week high (George and Hwang), while SPY is above its average."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    ratio = c / c.rolling(252, min_periods=252).max()
    pick = (ratio.rank(axis=1, ascending=False, method="first") <= top_k) & ratio.notna()
    pick = pick & _market_on(panel, _spy(panel)).values[:, None]
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k
    return hold_between_rebalances(w, month_end_mask(c.index))


def buy_and_hold_equal(panel, cols: list[str] | None = None):
    """Benchmark: equal weight in every ticker that has a price."""
    c = panel["close"][cols] if cols else panel["close"]
    w = _zero(panel)
    w[c.columns] = _equal(c.notna())
    return w


# Added after the first real-price run (Dec 25, 2026), to look for more strategies that hold up.
# They are judged by the same fixed rule, and the lab marks them, because choosing what to try
# after seeing results is itself a mild form of fitting.

def asset_class_momentum(panel, top_k: int = 3, lookback_months: int = 6):
    """Monthly: the top-K asset-class ETFs by trailing return, each only if that return is positive."""
    c = panel["close"][_cols(panel, ASSET_CLASS_ETFS)]
    mom = _momentum(c, lookback_months)
    pick = (mom.rank(axis=1, ascending=False) <= top_k) & (mom > 0)
    w = _zero(panel)
    w[c.columns] = pick.astype(float) / top_k
    return hold_between_rebalances(w, month_end_mask(c.index))


def low_vol_trend(panel, top_k: int = 10, vol_days: int = 126):
    """low_volatility, but in cash while SPY is below its 200-day average."""
    w = low_volatility(panel, top_k, vol_days)
    on = _market_on(panel, _spy(panel))
    return hold_between_rebalances(w.mul(on.astype(float), axis=0), month_end_mask(panel["close"].index))


def breadth_timing(panel, min_breadth: float = 0.5):
    """Hold all of 2005's largest stocks equally while at least `min_breadth` of them are above their 200-day average."""
    c = panel["close"][_cols(panel, STOCKS_2005)]
    above = (c > sma(c, 200)).where(sma(c, 200).notna())
    breadth = above.mean(axis=1)
    w = _zero(panel)
    w[c.columns] = _equal(c.notna()).mul((breadth >= min_breadth).astype(float), axis=0)
    return hold_between_rebalances(w, month_end_mask(c.index))


def bond_gold_trend(panel, sma_days: int = 200):
    """Diversifiers only: TLT, IEF and GLD, a third each, each held while above its average."""
    cols = _cols(panel, ["TLT", "IEF", "GLD"])
    c = panel["close"][cols]
    w = _zero(panel)
    w[cols] = ((c > sma(c, sma_days)).astype(float) / 3).where(sma(c, sma_days).notna(), 0.0)
    return hold_between_rebalances(w, month_end_mask(c.index))


# ----------------------------------------------------------------------------------------------
# candidate list (grids kept small on purpose: every extra setting is another chance to overfit)
# ----------------------------------------------------------------------------------------------

CANDIDATES: list[Candidate] = [
    Candidate("trend_switch", trend_switch, {"sma_days": [150, 200, 250]}, "etf", "trend",
              "SPY above its average, else IEF; checked monthly"),
    Candidate("dual_momentum", dual_momentum, {"lookback_months": [6, 9, 12]}, "etf", "rotation",
              "SPY vs EFA by trailing return; IEF when the winner trails bonds"),
    Candidate("sector_momentum", sector_momentum, {"top_k": [2, 3, 4], "lookback_months": [3, 6, 12]}, "etf",
              "rotation", "top SPDR sectors by trailing return, above their 200-day average"),
    Candidate("trend_risk_parity", trend_risk_parity, {"sma_days": [100, 200], "vol_days": [60]}, "etf", "trend",
              "8 asset classes, inverse-vol weights, each only above its average"),
    Candidate("vol_target", vol_target, {"target_vol": [0.10, 0.15, 0.20]}, "etf", "risk",
              "SPY sized to a volatility target, no leverage"),
    Candidate("ibs_reversion", ibs_reversion, {"entry_ibs": [0.1, 0.2, 0.3]}, "etf", "mean_reversion",
              "index ETFs closing near the day's low in an uptrend"),
    Candidate("rsi2_etf", rsi2_etf, {"entry_rsi": [5.0, 10.0, 15.0]}, "etf", "mean_reversion",
              "RSI(2) dips on index ETFs above the 200-day average"),
    Candidate("turn_of_month", turn_of_month, {"days_before": [1, 2], "days_after": [3, 4]}, "etf", "calendar",
              "SPY over the last/first days of each month"),
    Candidate("vix_spike", vix_spike, {"spike_mult": [1.15, 1.25, 1.35], "hold_days": [5, 10]}, "etf", "mean_reversion",
              "SPY after VIX jumps above its 10-day average"),
    Candidate("xs_momentum", xs_momentum, {"top_k": [5, 10], "lookback_months": [6, 12]}, "stocks", "momentum",
              "best 12-1 month return among 2005's largest stocks, SPY trend filter"),
    Candidate("low_volatility", low_volatility, {"top_k": [5, 10], "vol_days": [63, 126]}, "stocks", "defensive",
              "least volatile of 2005's largest stocks"),
    Candidate("short_term_reversal", short_term_reversal, {"top_k": [3, 5], "lookback_days": [3, 5]}, "stocks",
              "mean_reversion", "last week's biggest losers that are still in an uptrend, held a week"),
    Candidate("pullback_in_uptrend", pullback_in_uptrend, {"low_days": [5, 10]}, "stocks", "mean_reversion",
              "N-day-low closes above the 200-day average"),
    Candidate("near_52w_high", near_52w_high, {"top_k": [5, 10]}, "stocks", "momentum",
              "stocks nearest their 52-week high, SPY trend filter"),
]
CANDIDATES += [
    Candidate("asset_class_momentum", asset_class_momentum, {"top_k": [2, 3], "lookback_months": [6, 12]}, "etf",
              "rotation", "top asset-class ETFs by trailing return, only while that return is positive"),
    Candidate("low_vol_trend", low_vol_trend, {"top_k": [5, 10], "vol_days": [63, 126]}, "stocks", "defensive",
              "least volatile 2005 stocks, in cash when SPY is below its 200-day average"),
    Candidate("breadth_timing", breadth_timing, {"min_breadth": [0.4, 0.5, 0.6]}, "stocks", "trend",
              "all 2005 stocks while enough of them are above their 200-day average"),
    Candidate("bond_gold_trend", bond_gold_trend, {"sma_days": [150, 200]}, "etf", "trend",
              "TLT, IEF and GLD, each while above its average"),
]
ADDED_AFTER_FIRST_RUN = {"asset_class_momentum", "low_vol_trend", "breadth_timing", "bond_gold_trend"}

