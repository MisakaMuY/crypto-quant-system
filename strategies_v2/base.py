"""Unified strategy interface, market context, and fast NumPy technical indicators."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from validation_core.contracts import Bar


@dataclass(frozen=True)
class StrategyMeta:
    strategy_id: str
    catalog_ref: str  # e.g. "STR-003", "CHAN-001"
    name: str
    family: str  # 趋势 | 均值回归 | 价格行为 | 缠论 | 加密衍生品 | 横截面
    preferred_regimes: tuple[str, ...]  # TREND, RANGE, SQUEEZE, TRANSITION, CROWDED_FUNDING
    min_bars: int = 60
    timeframe: str = "5m"
    description: str = ""


@dataclass(frozen=True)
class StrategySignal:
    strategy_id: str
    side: str  # "LONG" | "SHORT" | "NO_TRADE"
    confidence: float = 0.0  # 0.0 .. 1.0
    entry_price: float = 0.0
    stop_price: float = 0.0
    take_profit_price: float = 0.0
    hold_bars: int = 18
    reason: str = ""


@dataclass
class MarketContext:
    inst_id: str
    ts_ms: np.ndarray  # bar end timestamps (int64)
    open: np.ndarray  # float64
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    funding_rate: float = 0.0
    btc_close: np.ndarray | None = None
    xs_return_rank: float | None = None  # 0.0 (weakest) .. 1.0 (strongest) in universe
    bars_raw: tuple[Bar, ...] = field(default_factory=tuple, repr=False)
    bars_15m_raw: tuple[Bar, ...] = field(default_factory=tuple, repr=False)

    @property
    def n(self) -> int:
        return int(len(self.close))

    def slice_prefix(self, end_idx: int) -> MarketContext:
        """Causal slice [0:end_idx] (no look-ahead)."""
        return MarketContext(
            inst_id=self.inst_id,
            ts_ms=self.ts_ms[:end_idx],
            open=self.open[:end_idx],
            high=self.high[:end_idx],
            low=self.low[:end_idx],
            close=self.close[:end_idx],
            volume=self.volume[:end_idx],
            funding_rate=self.funding_rate,
            btc_close=self.btc_close[:end_idx] if self.btc_close is not None else None,
            xs_return_rank=self.xs_return_rank,
            bars_raw=self.bars_raw[:end_idx] if self.bars_raw else (),
            bars_15m_raw=(),
        )

    @classmethod
    def from_bars(
        cls,
        inst_id: str,
        bars_5m: tuple[Bar, ...],
        *,
        bars_15m: tuple[Bar, ...] = (),
        funding_rate: float = 0.0,
        btc_close: np.ndarray | None = None,
        xs_return_rank: float | None = None,
    ) -> MarketContext:
        return cls(
            inst_id=inst_id,
            ts_ms=np.array([b.end_ms for b in bars_5m], dtype=np.int64),
            open=np.array([float(b.open) for b in bars_5m], dtype=np.float64),
            high=np.array([float(b.high) for b in bars_5m], dtype=np.float64),
            low=np.array([float(b.low) for b in bars_5m], dtype=np.float64),
            close=np.array([float(b.close) for b in bars_5m], dtype=np.float64),
            volume=np.array([float(b.volume or 0) for b in bars_5m], dtype=np.float64),
            funding_rate=funding_rate,
            btc_close=btc_close,
            xs_return_rank=xs_return_rank,
            bars_raw=bars_5m,
            bars_15m_raw=bars_15m,
        )


class StrategyV2(Protocol):
    meta: StrategyMeta

    def evaluate(self, ctx: MarketContext) -> StrategySignal: ...


def no_trade(strategy_id: str, reason: str) -> StrategySignal:
    return StrategySignal(strategy_id=strategy_id, side="NO_TRADE", confidence=0.0, reason=reason)


# ---------- Fast NumPy Technical Indicators ----------


def sma(arr: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if len(arr) < period or period <= 0:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[period - 1 :] = (cs[period:] - cs[:-period]) / period
    return out


def ema(arr: np.ndarray, period: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if len(arr) < period or period <= 0:
        return out
    alpha = 2.0 / (period + 1.0)
    out[period - 1] = float(np.mean(arr[:period]))
    for i in range(period, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    tr = np.empty(len(close), dtype=np.float64)
    tr[0] = high[0] - low[0]
    prev_c = close[:-1]
    tr[1:] = np.maximum(
        high[1:] - low[1:],
        np.maximum(np.abs(high[1:] - prev_c), np.abs(low[1:] - prev_c)),
    )
    return tr


def atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    out = np.full(len(close), np.nan, dtype=np.float64)
    if len(close) < period + 1:
        return out
    tr = true_range(high, low, close)
    out[period] = float(np.mean(tr[1 : period + 1]))
    for i in range(period + 1, len(close)):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def adx_di(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (adx, plus_di, minus_di)."""
    n = len(close)
    adx = np.full(n, np.nan, dtype=np.float64)
    pdi = np.full(n, np.nan, dtype=np.float64)
    mdi = np.full(n, np.nan, dtype=np.float64)
    if n < 2 * period + 2:
        return adx, pdi, mdi

    tr = true_range(high, low, close)
    up = np.diff(high, prepend=high[0])
    dn = np.diff(-low, prepend=-low[0])
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)

    tr_s = np.sum(tr[1 : period + 1])
    p_s = np.sum(pdm[1 : period + 1])
    m_s = np.sum(mdm[1 : period + 1])

    dx = np.full(n, np.nan, dtype=np.float64)
    for i in range(period, n):
        if i > period:
            tr_s = tr_s - tr_s / period + tr[i]
            p_s = p_s - p_s / period + pdm[i]
            m_s = m_s - m_s / period + mdm[i]
        if tr_s > 0:
            pdi[i] = 100.0 * p_s / tr_s
            mdi[i] = 100.0 * m_s / tr_s
            denom = pdi[i] + mdi[i]
            dx[i] = 100.0 * abs(pdi[i] - mdi[i]) / denom if denom > 0 else 0.0

    start = 2 * period - 1
    if start < n:
        adx[start] = float(np.nanmean(dx[period : start + 1]))
        for i in range(start + 1, n):
            adx[i] = (adx[i - 1] * (period - 1) + dx[i]) / period
    return adx, pdi, mdi


def rsi(close: np.ndarray, period: int = 14) -> np.ndarray:
    out = np.full(len(close), np.nan, dtype=np.float64)
    if len(close) < period + 2:
        return out
    diff = np.diff(close)
    gains = np.where(diff > 0, diff, 0.0)
    losses = np.where(diff < 0, -diff, 0.0)
    avg_g = float(np.mean(gains[:period]))
    avg_l = float(np.mean(losses[:period]))
    out[period] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    for i in range(period + 1, len(close)):
        avg_g = (avg_g * (period - 1) + gains[i - 1]) / period
        avg_l = (avg_l * (period - 1) + losses[i - 1]) / period
        out[i] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def macd(
    close: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (dif, dea, hist) where hist = 2 * (dif - dea)."""
    e_fast = ema(close, fast)
    e_slow = ema(close, slow)
    dif = e_fast - e_slow
    valid = np.where(~np.isnan(dif))[0]
    dea = np.full(len(close), np.nan, dtype=np.float64)
    if len(valid) >= signal:
        first = int(valid[0])
        sub_dea = ema(dif[first:], signal)
        dea[first:] = sub_dea
    hist = 2.0 * (dif - dea)
    return dif, dea, hist


def bollinger(close: np.ndarray, period: int = 20, num_std: float = 2.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mid = sma(close, period)
    std = np.full(len(close), np.nan, dtype=np.float64)
    for i in range(period - 1, len(close)):
        std[i] = float(np.std(close[i - period + 1 : i + 1]))
    return mid, mid - num_std * std, mid + num_std * std


def keltner(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    period: int = 20,
    mult: float = 1.5,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mid = ema(close, period)
    a = atr(high, low, close, period)
    return mid, mid - mult * a, mid + mult * a


def rolling_vwap(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, volume: np.ndarray, period: int = 48
) -> np.ndarray:
    tp = (high + low + close) / 3.0
    out = np.full(len(close), np.nan, dtype=np.float64)
    if len(close) < period:
        return out
    pv = tp * volume
    cs_pv = np.cumsum(np.insert(pv, 0, 0.0))
    cs_v = np.cumsum(np.insert(volume, 0, 0.0))
    denom = cs_v[period:] - cs_v[:-period]
    numer = cs_pv[period:] - cs_pv[:-period]
    out[period - 1 :] = np.where(denom > 0, numer / denom, np.nan)
    return out


def supertrend(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    period: int = 10,
    mult: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (trend_line, direction) where direction is +1 (bullish) or -1 (bearish)."""
    n = len(close)
    a = atr(high, low, close, period)
    hl2 = (high + low) / 2.0
    upper = hl2 + mult * a
    lower = hl2 - mult * a
    direction = np.zeros(n, dtype=np.int8)
    line = np.full(n, np.nan, dtype=np.float64)
    start = period + 1
    if start >= n:
        return line, direction

    final_upper = upper.copy()
    final_lower = lower.copy()
    direction[start] = 1 if close[start] >= hl2[start] else -1
    line[start] = final_lower[start] if direction[start] == 1 else final_upper[start]

    for i in range(start + 1, n):
        if np.isnan(a[i]):
            continue
        if upper[i] < final_upper[i - 1] or close[i - 1] > final_upper[i - 1]:
            final_upper[i] = upper[i]
        else:
            final_upper[i] = final_upper[i - 1]
        if lower[i] > final_lower[i - 1] or close[i - 1] < final_lower[i - 1]:
            final_lower[i] = lower[i]
        else:
            final_lower[i] = final_lower[i - 1]

        if direction[i - 1] == 1:
            if close[i] < final_lower[i]:
                direction[i] = -1
                line[i] = final_upper[i]
            else:
                direction[i] = 1
                line[i] = final_lower[i]
        else:
            if close[i] > final_upper[i]:
                direction[i] = 1
                line[i] = final_lower[i]
            else:
                direction[i] = -1
                line[i] = final_upper[i]
    return line, direction
