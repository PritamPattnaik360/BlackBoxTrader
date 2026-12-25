"""
Market indicator library: vectorised, causal (each value uses only bars up to that row).

Every function takes pandas Series / a DataFrame with lowercase ``open, high, low, close, volume``
columns and returns Series aligned to the input index, so the same code serves the live engine
(last row) and the backtester (whole history). Only pandas and numpy are used.

Trend:       sma, ema, macd, adx (+DI / -DI), supertrend, donchian, keltner
Momentum:    rsi, stochastic, williams_r, cci, roc
Volatility:  true_range, atr, bollinger
Volume:      obv, mfi, cmf, rolling_vwap, relative_volume

``features(df)`` returns all of them as one DataFrame (one column per indicator).
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothing (RMA), the average RSI, ATR and ADX are defined with."""
    return s.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()


# ── Trend ─────────────────────────────────────────────────────────────────────

def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def ema(close: pd.Series, n: int) -> pd.Series:
    return close.ewm(span=n, min_periods=n, adjust=False).mean()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    sig = line.ewm(span=signal, adjust=False).mean()
    out = pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})
    out.iloc[: slow - 1] = np.nan
    return out


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    """Average Directional Index with +DI / -DI (Wilder). ADX > 20-25 = a trend worth following."""
    high, low = df["high"], df["low"]
    up, down = high.diff(), -low.diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    atr_ = _wilder(true_range(df), n)
    plus_di = 100 * _wilder(plus_dm, n) / atr_.replace(0, np.nan)
    minus_di = 100 * _wilder(minus_dm, n) / atr_.replace(0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return pd.DataFrame({"adx": _wilder(dx, n), "plus_di": plus_di, "minus_di": minus_di})


def supertrend(df: pd.DataFrame, n: int = 10, mult: float = 3.0) -> pd.DataFrame:
    """
    Supertrend: an ATR band that trails price and flips side when price closes through it.
    direction = +1 (uptrend, line below price) / -1 (downtrend, line above price), 0 during warm-up.
    """
    hl2 = ((df["high"] + df["low"]) / 2).values
    a = atr(df, n).values
    close = df["close"].values
    upper_basic, lower_basic = hl2 + mult * a, hl2 - mult * a
    m = len(df)
    upper, lower = np.full(m, np.nan), np.full(m, np.nan)
    line, direction = np.full(m, np.nan), np.zeros(m)
    for i in range(m):
        if np.isnan(a[i]):
            continue
        if i == 0 or np.isnan(upper[i - 1]):
            upper[i], lower[i] = upper_basic[i], lower_basic[i]
            direction[i] = 1 if close[i] >= hl2[i] else -1
        else:
            upper[i] = upper_basic[i] if (upper_basic[i] < upper[i - 1] or close[i - 1] > upper[i - 1]) else upper[i - 1]
            lower[i] = lower_basic[i] if (lower_basic[i] > lower[i - 1] or close[i - 1] < lower[i - 1]) else lower[i - 1]
            if direction[i - 1] == 1:
                direction[i] = -1 if close[i] < lower[i] else 1
            else:
                direction[i] = 1 if close[i] > upper[i] else -1
        line[i] = lower[i] if direction[i] == 1 else upper[i]
    return pd.DataFrame({"supertrend": line, "supertrend_dir": direction}, index=df.index)


def donchian(df: pd.DataFrame, n: int = 20) -> pd.DataFrame:
    """Highest high / lowest low of the previous n bars (excludes the current bar, so a
    close above ``donchian_high`` is a genuine n-bar breakout)."""
    return pd.DataFrame({
        "donchian_high": df["high"].rolling(n, min_periods=n).max().shift(1),
        "donchian_low": df["low"].rolling(n, min_periods=n).min().shift(1),
    })


def keltner(df: pd.DataFrame, n: int = 20, mult: float = 2.0) -> pd.DataFrame:
    mid = ema(df["close"], n)
    a = atr(df, n)
    return pd.DataFrame({"keltner_mid": mid, "keltner_upper": mid + mult * a, "keltner_lower": mid - mult * a})


# ── Momentum / oscillators ────────────────────────────────────────────────────

def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain, loss = _wilder(d.clip(lower=0), n), _wilder((-d).clip(lower=0), n)
    out = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    return out.where(loss != 0, 100.0).where(gain.notna())


def stochastic(df: pd.DataFrame, k: int = 14, d: int = 3) -> pd.DataFrame:
    lo, hi = df["low"].rolling(k, min_periods=k).min(), df["high"].rolling(k, min_periods=k).max()
    pct_k = 100 * (df["close"] - lo) / (hi - lo).replace(0, np.nan)
    return pd.DataFrame({"stoch_k": pct_k, "stoch_d": pct_k.rolling(d, min_periods=d).mean()})


def williams_r(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """-100 (at the n-bar low) .. 0 (at the n-bar high)."""
    lo, hi = df["low"].rolling(n, min_periods=n).min(), df["high"].rolling(n, min_periods=n).max()
    return -100 * (hi - df["close"]) / (hi - lo).replace(0, np.nan)


def cci(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    mean = tp.rolling(n, min_periods=n).mean()
    mad = tp.rolling(n, min_periods=n).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (tp - mean) / (0.015 * mad.replace(0, np.nan))


def roc(close: pd.Series, n: int = 10) -> pd.Series:
    return close / close.shift(n) - 1


# ── Volatility ────────────────────────────────────────────────────────────────

def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = close.rolling(n, min_periods=n).mean()
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    return pd.DataFrame({
        "bb_mid": mid, "bb_upper": upper, "bb_lower": lower,
        "bb_pct_b": (close - lower) / (upper - lower).replace(0, np.nan),   # 0 = lower band, 1 = upper
        "bb_width": (upper - lower) / mid.replace(0, np.nan),
    })


# ── Volume ────────────────────────────────────────────────────────────────────

def obv(df: pd.DataFrame) -> pd.Series:
    return (np.sign(df["close"].diff()).fillna(0) * df["volume"]).cumsum()


def mfi(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """Money Flow Index: a volume-weighted RSI, 0-100."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    flow = tp * df["volume"]
    up = flow.where(tp.diff() > 0, 0.0).rolling(n, min_periods=n).sum()
    down = flow.where(tp.diff() < 0, 0.0).rolling(n, min_periods=n).sum()
    out = 100 - 100 / (1 + up / down.replace(0, np.nan))
    return out.where(down != 0, 100.0).where(up.notna())


def cmf(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """Chaikin Money Flow, -1..1: where in each bar's range the close lands, volume-weighted."""
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    mfm = (((df["close"] - df["low"]) - (df["high"] - df["close"])) / rng).fillna(0)
    vol_sum = df["volume"].rolling(n, min_periods=n).sum()
    return (mfm * df["volume"]).rolling(n, min_periods=n).sum() / vol_sum.replace(0, np.nan)


def rolling_vwap(df: pd.DataFrame, n: int = 20) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    return (tp * df["volume"]).rolling(n, min_periods=n).sum() / df["volume"].rolling(n, min_periods=n).sum().replace(0, np.nan)


def relative_volume(df: pd.DataFrame, n: int = 20) -> pd.Series:
    """Today's volume vs the average of the previous n bars."""
    return df["volume"] / df["volume"].rolling(n, min_periods=n).mean().shift(1).replace(0, np.nan)


# ── Everything at once ────────────────────────────────────────────────────────

def features(df: pd.DataFrame) -> pd.DataFrame:
    """All indicators above as columns of one DataFrame, aligned to ``df.index``."""
    c = df["close"]
    out = pd.DataFrame(index=df.index)
    for n in (20, 50, 200):
        out[f"sma_{n}"] = sma(c, n)
    for n in (12, 26, 50, 200):
        out[f"ema_{n}"] = ema(c, n)
    out["rsi_2"], out["rsi_14"] = rsi(c, 2), rsi(c, 14)
    out["roc_10"], out["roc_20"] = roc(c, 10), roc(c, 20)
    out["williams_r"] = williams_r(df)
    out["cci_20"] = cci(df)
    out["atr_14"] = atr(df)
    out["atr_pct"] = out["atr_14"] / c
    out["obv"] = obv(df)
    out["mfi_14"] = mfi(df)
    out["cmf_20"] = cmf(df)
    out["vwap_20"] = rolling_vwap(df)
    out["rvol_20"] = relative_volume(df)
    blocks = [macd(c), adx(df), supertrend(df), donchian(df, 20), donchian(df, 55).add_suffix("_55"),
              keltner(df), stochastic(df), bollinger(c)]
    return pd.concat([out, *blocks], axis=1)
