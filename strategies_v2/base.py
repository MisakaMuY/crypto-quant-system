"""Unified strategy interface, market context, and fast NumPy technical indicators."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from validation_core.contracts import Bar


def _freeze_array(arr: np.ndarray) -> np.ndarray:
    arr.setflags(write=False)
    return arr


class _CausalIndicatorCache:
    """Thread-safe shared causal indicator cache over root OHLCV arrays."""

    def __init__(
        self,
        open_: np.ndarray,
        high: np.ndarray,
        low: np.ndarray,
        close: np.ndarray,
        volume: np.ndarray,
    ) -> None:
        self.open = open_
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume
        self._data: dict[Any, Any] = {}
        self._lock = threading.RLock()

    def get(self, key: Any, default: Any = None) -> Any:
        return self._data.get(key, default)

    def get_or_compute(self, key: Any, fn: Callable[[], Any]) -> Any:
        val = self._data.get(key)
        if val is not None:
            return val
        computed = fn()
        with self._lock:
            existing = self._data.get(key)
            if existing is not None:
                return existing
            self._data[key] = computed
            return computed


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
    _ind_cache: _CausalIndicatorCache | None = field(
        default=None, repr=False, compare=False
    )

    def __getstate__(self) -> dict[str, Any]:
        state = self.__dict__.copy()
        state["_ind_cache"] = None
        return state

    def _get_cache(self) -> _CausalIndicatorCache:
        cache = self._ind_cache
        if cache is None:
            cache = _CausalIndicatorCache(
                self.open, self.high, self.low, self.close, self.volume
            )
            self._ind_cache = cache
        return cache

    @property
    def n(self) -> int:
        return int(len(self.close))

    def slice_prefix(self, end_idx: int) -> MarketContext:
        """Causal slice [0:end_idx] (no look-ahead)."""
        end = max(0, self.n + end_idx) if end_idx < 0 else min(end_idx, self.n)
        return MarketContext(
            inst_id=self.inst_id,
            ts_ms=self.ts_ms[:end],
            open=self.open[:end],
            high=self.high[:end],
            low=self.low[:end],
            close=self.close[:end],
            volume=self.volume[:end],
            funding_rate=self.funding_rate,
            btc_close=self.btc_close[:end] if self.btc_close is not None else None,
            xs_return_rank=self.xs_return_rank,
            bars_raw=self.bars_raw[:end] if self.bars_raw else (),
            bars_15m_raw=(),
            _ind_cache=self._get_cache(),
        )

    def sma(self, period: int) -> np.ndarray:
        c = self._get_cache()
        arr = c.get_or_compute(("sma", period), lambda: _freeze_array(sma(c.close, period)))
        return arr[: self.n]

    def ema(self, period: int) -> np.ndarray:
        c = self._get_cache()
        arr = c.get_or_compute(("ema", period), lambda: _freeze_array(ema(c.close, period)))
        return arr[: self.n]

    def true_range(self) -> np.ndarray:
        n = self.n
        if n <= 0:
            return _freeze_array(np.empty(0, dtype=np.float64))
        c = self._get_cache()
        arr = c.get_or_compute("tr", lambda: _freeze_array(true_range(c.high, c.low, c.close)))
        return arr[:n]

    def atr(self, period: int = 14) -> np.ndarray:
        c = self._get_cache()
        arr = c.get_or_compute(
            ("atr", period),
            lambda: _freeze_array(atr(c.high, c.low, c.close, period)),
        )
        return arr[: self.n]

    def adx_di(self, period: int = 14) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        n = self.n
        if n < 2 * period + 2:
            return (
                _freeze_array(np.full(n, np.nan, dtype=np.float64)),
                _freeze_array(np.full(n, np.nan, dtype=np.float64)),
                _freeze_array(np.full(n, np.nan, dtype=np.float64)),
            )
        c = self._get_cache()
        adx_a, pdi_a, mdi_a = c.get_or_compute(
            ("adx_di", period),
            lambda: tuple(_freeze_array(x) for x in adx_di(c.high, c.low, c.close, period)),
        )
        return adx_a[:n], pdi_a[:n], mdi_a[:n]

    def rsi(self, period: int = 14) -> np.ndarray:
        n = self.n
        if n < period + 2:
            return _freeze_array(np.full(n, np.nan, dtype=np.float64))
        c = self._get_cache()
        arr = c.get_or_compute(("rsi", period), lambda: _freeze_array(rsi(c.close, period)))
        return arr[:n]

    def macd(
        self, fast: int = 12, slow: int = 26, signal: int = 9
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        c = self._get_cache()
        dif, dea, hist = c.get_or_compute(
            ("macd", fast, slow, signal),
            lambda: tuple(_freeze_array(x) for x in macd(c.close, fast, slow, signal)),
        )
        n = self.n
        return dif[:n], dea[:n], hist[:n]

    def bollinger(
        self, period: int = 20, num_std: float = 2.0
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        c = self._get_cache()
        mid, lo, hi = c.get_or_compute(
            ("bollinger", period, float(num_std)),
            lambda: tuple(_freeze_array(x) for x in bollinger(c.close, period, num_std)),
        )
        n = self.n
        return mid[:n], lo[:n], hi[:n]

    def keltner(
        self, period: int = 20, mult: float = 1.5
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        c = self._get_cache()

        def _calc() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
            mid = c.get_or_compute(("ema", period), lambda: _freeze_array(ema(c.close, period)))
            a = c.get_or_compute(
                ("atr", period), lambda: _freeze_array(atr(c.high, c.low, c.close, period))
            )
            return (mid, _freeze_array(mid - mult * a), _freeze_array(mid + mult * a))

        mid, lo, hi = c.get_or_compute(("keltner", period, float(mult)), _calc)
        n = self.n
        return mid[:n], lo[:n], hi[:n]

    def rolling_vwap(self, period: int = 48) -> np.ndarray:
        c = self._get_cache()
        arr = c.get_or_compute(
            ("rolling_vwap", period),
            lambda: _freeze_array(rolling_vwap(c.high, c.low, c.close, c.volume, period)),
        )
        return arr[: self.n]

    def supertrend(self, period: int = 10, mult: float = 3.0) -> tuple[np.ndarray, np.ndarray]:
        c = self._get_cache()

        def _calc() -> tuple[np.ndarray, np.ndarray]:
            a = c.get_or_compute(
                ("atr", period), lambda: _freeze_array(atr(c.high, c.low, c.close, period))
            )
            line, direction = _supertrend_from_atr(
                c.high, c.low, c.close, a, period=period, mult=mult
            )
            return _freeze_array(line), _freeze_array(direction)

        line, direction = c.get_or_compute(("supertrend", period, float(mult)), _calc)
        n = self.n
        return line[:n], direction[:n]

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
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period or period <= 0:
        return out
    alpha = 2.0 / (period + 1.0)
    one_m = 1.0 - alpha
    vals = arr.tolist()
    prev = sum(vals[:period]) / period
    res = [prev]
    for i in range(period, n):
        prev = alpha * vals[i] + one_m * prev
        res.append(prev)
    out[period - 1 :] = res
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
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period + 1:
        return out
    tr = true_range(high, low, close).tolist()
    prev = sum(tr[1 : period + 1]) / period
    res = [prev]
    pm1 = period - 1.0
    inv_p = 1.0 / period
    for i in range(period + 1, n):
        prev = (prev * pm1 + tr[i]) * inv_p
        res.append(prev)
    out[period:] = res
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

    tr_l = true_range(high, low, close).tolist()
    up = np.diff(high, prepend=high[0])
    dn = np.diff(-low, prepend=-low[0])
    pdm_l = np.where((up > dn) & (up > 0), up, 0.0).tolist()
    mdm_l = np.where((dn > up) & (dn > 0), dn, 0.0).tolist()

    tr_s = sum(tr_l[1 : period + 1])
    p_s = sum(pdm_l[1 : period + 1])
    m_s = sum(mdm_l[1 : period + 1])

    inv_p = 1.0 / period
    keep = 1.0 - inv_p
    pdi_l: list[float] = []
    mdi_l: list[float] = []
    dx_l: list[float] = []
    for i in range(period, n):
        if i > period:
            tr_s = tr_s * keep + tr_l[i]
            p_s = p_s * keep + pdm_l[i]
            m_s = m_s * keep + mdm_l[i]
        if tr_s > 0.0:
            pv = 100.0 * p_s / tr_s
            mv = 100.0 * m_s / tr_s
            denom = pv + mv
            pdi_l.append(pv)
            mdi_l.append(mv)
            dx_l.append(100.0 * abs(pv - mv) / denom if denom > 0.0 else 0.0)
        else:
            pdi_l.append(float("nan"))
            mdi_l.append(float("nan"))
            dx_l.append(float("nan"))

    pdi[period:] = pdi_l
    mdi[period:] = mdi_l
    start = 2 * period - 1
    if start < n:
        dx_head = [x for x in dx_l[:period] if x == x]
        prev = (sum(dx_head) / len(dx_head)) if dx_head else float("nan")
        adx_l = [prev]
        pm1 = period - 1.0
        for j in range(period, len(dx_l)):
            prev = (prev * pm1 + dx_l[j]) * inv_p
            adx_l.append(prev)
        adx[start:] = adx_l
    return adx, pdi, mdi


def rsi(close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period + 2:
        return out
    diff = np.diff(close)
    gains = np.where(diff > 0, diff, 0.0).tolist()
    losses = np.where(diff < 0, -diff, 0.0).tolist()
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    res = [100.0 if avg_l == 0.0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)]
    pm1 = period - 1.0
    inv_p = 1.0 / period
    for i in range(period, n - 1):
        avg_g = (avg_g * pm1 + gains[i]) * inv_p
        avg_l = (avg_l * pm1 + losses[i]) * inv_p
        res.append(100.0 if avg_l == 0.0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l))
    out[period:] = res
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
    n = len(close)
    mid = sma(close, period)
    std = np.full(n, np.nan, dtype=np.float64)
    if n >= period and period > 0:
        windows = np.lib.stride_tricks.sliding_window_view(close, period)
        std[period - 1 :] = np.std(windows, axis=-1)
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
    out[period - 1 :] = np.divide(
        numer,
        denom,
        out=np.full(len(numer), np.nan, dtype=np.float64),
        where=denom > 0,
    )
    return out


def _supertrend_from_atr(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    a: np.ndarray,
    *,
    period: int = 10,
    mult: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(close)
    hl2 = (high + low) / 2.0
    upper = hl2 + mult * a
    lower = hl2 - mult * a
    direction = np.zeros(n, dtype=np.int8)
    line = np.full(n, np.nan, dtype=np.float64)
    start = period + 1
    if start >= n:
        return line, direction

    a_l = a.tolist()
    c_l = close.tolist()
    hl2_l = hl2.tolist()
    up_l = upper.tolist()
    lo_l = lower.tolist()
    dir_l = [0] * n
    line_l = [float("nan")] * n

    d0 = 1 if c_l[start] >= hl2_l[start] else -1
    dir_l[start] = d0
    line_l[start] = lo_l[start] if d0 == 1 else up_l[start]

    for i in range(start + 1, n):
        ai = a_l[i]
        if ai != ai:
            continue
        prev_up = up_l[i - 1]
        if up_l[i] < prev_up or c_l[i - 1] > prev_up:
            fu = up_l[i]
        else:
            fu = prev_up
        up_l[i] = fu

        prev_lo = lo_l[i - 1]
        if lo_l[i] > prev_lo or c_l[i - 1] < prev_lo:
            fl = lo_l[i]
        else:
            fl = prev_lo
        lo_l[i] = fl

        if dir_l[i - 1] == 1:
            if c_l[i] < fl:
                dir_l[i] = -1
                line_l[i] = fu
            else:
                dir_l[i] = 1
                line_l[i] = fl
        else:
            if c_l[i] > fu:
                dir_l[i] = 1
                line_l[i] = fl
            else:
                dir_l[i] = -1
                line_l[i] = fu

    line[:] = line_l
    direction[:] = dir_l
    return line, direction


def supertrend(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    period: int = 10,
    mult: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (trend_line, direction) where direction is +1 (bullish) or -1 (bearish)."""
    a = atr(high, low, close, period)
    return _supertrend_from_atr(high, low, close, a, period=period, mult=mult)
