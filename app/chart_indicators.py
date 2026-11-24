"""Quantitative technical indicators & Chan Theory overlays for the live K-line chart."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from strategies_v2.base import MarketContext
from strategies_v2.chan import ChanAnalysis, analyze_chan
from validation_core.contracts import Bar


@dataclass(frozen=True)
class QuantSummary:
    regime: str  # "趋势 TREND" | "震荡 RANGE" | "过渡 TRANSITION"
    trend_bias: str  # "多头偏强" | "空头偏强" | "中性震荡"
    atr14: float
    atr_pct: float
    adx14: float
    rsi14: float
    boll_width_pct: float
    chan_text: str
    nearest_support: float | None
    nearest_resistance: float | None


@dataclass(frozen=True)
class ChartIndicators:
    ts_ms: np.ndarray
    end_ms: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray

    # Moving averages
    ma5: np.ndarray
    ma10: np.ndarray
    ma20: np.ndarray
    ma60: np.ndarray
    ema7: np.ndarray
    ema25: np.ndarray
    ema99: np.ndarray

    # Bollinger Bands (20, 2)
    boll_upper: np.ndarray
    boll_mid: np.ndarray
    boll_lower: np.ndarray

    # Parabolic SAR
    sar: np.ndarray
    sar_dir: np.ndarray  # +1 below price (bull), -1 above price (bear)

    # VWAP (UTC daily reset)
    vwap: np.ndarray

    # SuperTrend (10, 3.0)
    supertrend: np.ndarray
    supertrend_dir: np.ndarray  # +1 bull, -1 bear

    # Auto Support / Resistance levels
    support_levels: tuple[float, ...]
    resistance_levels: tuple[float, ...]

    # Chan Theory (strokes, zhongshus, BS points)
    chan: ChanAnalysis | None

    # Sub-chart indicators
    vol_ma5: np.ndarray
    vol_ma10: np.ndarray
    macd_dif: np.ndarray
    macd_dea: np.ndarray
    macd_hist: np.ndarray
    rsi6: np.ndarray
    rsi12: np.ndarray
    rsi24: np.ndarray
    kdj_k: np.ndarray
    kdj_d: np.ndarray
    kdj_j: np.ndarray

    # Quant summary
    summary: QuantSummary


def _sma(arr: np.ndarray, period: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period or period <= 0:
        return out
    csum = np.cumsum(np.insert(arr, 0, 0.0))
    out[period - 1 :] = (csum[period:] - csum[:-period]) / period
    return out


def _ema(arr: np.ndarray, period: int) -> np.ndarray:
    n = len(arr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or period <= 0:
        return out
    alpha = 2.0 / (period + 1.0)
    out[0] = arr[0]
    for i in range(1, n):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def _boll(close: np.ndarray, period: int = 20, mult: float = 2.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(close)
    mid = _sma(close, period)
    upper = np.full(n, np.nan, dtype=np.float64)
    lower = np.full(n, np.nan, dtype=np.float64)
    if n < period:
        return upper, mid, lower
    csum = np.cumsum(np.insert(close, 0, 0.0))
    csum2 = np.cumsum(np.insert(close * close, 0, 0.0))
    mean = (csum[period:] - csum[:-period]) / period
    var = np.maximum(0.0, (csum2[period:] - csum2[:-period]) / period - mean * mean)
    std = np.sqrt(var)
    upper[period - 1 :] = mean + mult * std
    lower[period - 1 :] = mean - mult * std
    return upper, mid, lower


def _true_range(high: np.ndarray, low: np.ndarray, close: np.ndarray) -> np.ndarray:
    n = len(close)
    tr = np.zeros(n, dtype=np.float64)
    if n == 0:
        return tr
    tr[0] = high[0] - low[0]
    for i in range(1, n):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
    return tr


def _atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period:
        return out
    tr = _true_range(high, low, close)
    out[period - 1] = float(np.mean(tr[:period]))
    for i in range(period, n):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def _adx(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period * 2:
        return out
    tr = _true_range(high, low, close)
    plus_dm = np.zeros(n, dtype=np.float64)
    minus_dm = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        up = high[i] - high[i - 1]
        dn = low[i - 1] - low[i]
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0

    tr_s = float(np.sum(tr[1 : period + 1]))
    p_s = float(np.sum(plus_dm[1 : period + 1]))
    m_s = float(np.sum(minus_dm[1 : period + 1]))
    dx = np.full(n, np.nan, dtype=np.float64)

    for i in range(period, n):
        if i > period:
            tr_s = tr_s - (tr_s / period) + tr[i]
            p_s = p_s - (p_s / period) + plus_dm[i]
            m_s = m_s - (m_s / period) + minus_dm[i]
        if tr_s > 0:
            pdi = 100.0 * p_s / tr_s
            mdi = 100.0 * m_s / tr_s
            denom = pdi + mdi
            dx[i] = 100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0

    first_idx = period * 2 - 1
    valid_dx = dx[period : first_idx + 1]
    if np.all(np.isfinite(valid_dx)):
        out[first_idx] = float(np.mean(valid_dx))
        for i in range(first_idx + 1, n):
            if np.isfinite(dx[i]):
                out[i] = (out[i - 1] * (period - 1) + dx[i]) / period
    return out


def _parabolic_sar(
    high: np.ndarray, low: np.ndarray, step: float = 0.02, max_af: float = 0.20
) -> tuple[np.ndarray, np.ndarray]:
    n = len(high)
    sar = np.full(n, np.nan, dtype=np.float64)
    direction = np.ones(n, dtype=np.int8)
    if n < 2:
        return sar, direction

    bull = high[1] >= high[0]
    af = step
    ep = high[1] if bull else low[1]
    cur_sar = low[0] if bull else high[0]
    sar[0] = cur_sar
    direction[0] = 1 if bull else -1

    for i in range(1, n):
        cur_sar = cur_sar + af * (ep - cur_sar)
        if bull:
            if i >= 2:
                cur_sar = min(cur_sar, low[i - 1], low[i - 2])
            else:
                cur_sar = min(cur_sar, low[i - 1])
            if low[i] < cur_sar:
                bull = False
                cur_sar = ep
                ep = low[i]
                af = step
            else:
                if high[i] > ep:
                    ep = high[i]
                    af = min(af + step, max_af)
        else:
            if i >= 2:
                cur_sar = max(cur_sar, high[i - 1], high[i - 2])
            else:
                cur_sar = max(cur_sar, high[i - 1])
            if high[i] > cur_sar:
                bull = True
                cur_sar = ep
                ep = high[i]
                af = step
            else:
                if low[i] < ep:
                    ep = low[i]
                    af = min(af + step, max_af)
        sar[i] = cur_sar
        direction[i] = 1 if bull else -1
    return sar, direction


def _supertrend(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 10, mult: float = 3.0
) -> tuple[np.ndarray, np.ndarray]:
    n = len(close)
    st = np.full(n, np.nan, dtype=np.float64)
    direction = np.ones(n, dtype=np.int8)
    atr_vals = _atr(high, low, close, period)
    if n < period + 1:
        return st, direction

    hl2 = (high + low) * 0.5
    upper_basic = hl2 + mult * atr_vals
    lower_basic = hl2 - mult * atr_vals
    final_upper = np.copy(upper_basic)
    final_lower = np.copy(lower_basic)

    start = period - 1
    st[start] = final_lower[start]
    direction[start] = 1

    for i in range(start + 1, n):
        if np.isnan(atr_vals[i]):
            continue
        if upper_basic[i] < final_upper[i - 1] or close[i - 1] > final_upper[i - 1]:
            final_upper[i] = upper_basic[i]
        else:
            final_upper[i] = final_upper[i - 1]

        if lower_basic[i] > final_lower[i - 1] or close[i - 1] < final_lower[i - 1]:
            final_lower[i] = lower_basic[i]
        else:
            final_lower[i] = final_lower[i - 1]

        prev_dir = direction[i - 1]
        if prev_dir == 1:
            if close[i] < final_lower[i]:
                direction[i] = -1
                st[i] = final_upper[i]
            else:
                direction[i] = 1
                st[i] = final_lower[i]
        else:
            if close[i] > final_upper[i]:
                direction[i] = 1
                st[i] = final_lower[i]
            else:
                direction[i] = -1
                st[i] = final_upper[i]
    return st, direction


def _vwap(ts_ms: np.ndarray, high: np.ndarray, low: np.ndarray, close: np.ndarray, volume: np.ndarray) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return out
    day_ms = 86_400_000
    cum_pv = 0.0
    cum_v = 0.0
    cur_day = -1
    for i in range(n):
        d = int(ts_ms[i] // day_ms)
        if d != cur_day:
            cur_day = d
            cum_pv = 0.0
            cum_v = 0.0
        tp = (high[i] + low[i] + close[i]) / 3.0
        v = max(0.0, float(volume[i]))
        cum_pv += tp * v
        cum_v += v
        out[i] = (cum_pv / cum_v) if cum_v > 0 else tp
    return out


def _rsi(close: np.ndarray, period: int) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= period:
        return out
    delta = np.diff(close)
    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)
    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def _kdj(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = 9
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(close)
    k = np.full(n, np.nan, dtype=np.float64)
    d = np.full(n, np.nan, dtype=np.float64)
    j = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return k, d, j
    prev_k, prev_d = 50.0, 50.0
    for i in range(n):
        lo_i = max(0, i - period + 1)
        ll = float(np.min(low[lo_i : i + 1]))
        hh = float(np.max(high[lo_i : i + 1]))
        rsv = ((close[i] - ll) / (hh - ll) * 100.0) if hh > ll else 50.0
        prev_k = (2.0 / 3.0) * prev_k + (1.0 / 3.0) * rsv
        prev_d = (2.0 / 3.0) * prev_d + (1.0 / 3.0) * prev_k
        k[i] = prev_k
        d[i] = prev_d
        j[i] = 3.0 * prev_k - 2.0 * prev_d
    return k, d, j


def _support_resistance(
    high: np.ndarray, low: np.ndarray, close: np.ndarray, window: int = 5
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    n = len(close)
    if n < window * 2 + 1:
        return (), ()
    last_close = float(close[-1])
    piv_hi: list[float] = []
    piv_lo: list[float] = []
    for i in range(window, n - window):
        if high[i] == np.max(high[i - window : i + window + 1]):
            piv_hi.append(float(high[i]))
        if low[i] == np.min(low[i - window : i + window + 1]):
            piv_lo.append(float(low[i]))

    def _cluster(levels: list[float], tol_pct: float = 0.004) -> list[float]:
        if not levels:
            return []
        levels_sorted = sorted(levels)
        clusters: list[list[float]] = [[levels_sorted[0]]]
        for lv in levels_sorted[1:]:
            if abs(lv - clusters[-1][-1]) / max(lv, 1e-12) <= tol_pct:
                clusters[-1].append(lv)
            else:
                clusters.append([lv])
        # Sort by touch count desc, then proximity to last_close
        clusters.sort(key=lambda c: (-len(c), abs(float(np.mean(c)) - last_close)))
        return [float(np.mean(c)) for c in clusters]

    res = [lv for lv in _cluster(piv_hi) if lv >= last_close * 0.999][:3]
    sup = [lv for lv in _cluster(piv_lo) if lv <= last_close * 1.001][:3]
    res.sort()
    sup.sort(reverse=True)
    return tuple(sup), tuple(res)


def compute_chart_indicators(
    inst_id: str, bars: tuple[Bar, ...] | list[Bar], funding_rate: float = 0.0
) -> ChartIndicators:
    n = len(bars)
    ts_ms = np.array([b.start_ms for b in bars], dtype=np.int64)
    end_ms = np.array([b.end_ms for b in bars], dtype=np.int64)
    open_ = np.array([float(b.open) for b in bars], dtype=np.float64)
    high = np.array([float(b.high) for b in bars], dtype=np.float64)
    low = np.array([float(b.low) for b in bars], dtype=np.float64)
    close = np.array([float(b.close) for b in bars], dtype=np.float64)
    volume = np.array([float(b.volume or 0) for b in bars], dtype=np.float64)

    ma5 = _sma(close, 5)
    ma10 = _sma(close, 10)
    ma20 = _sma(close, 20)
    ma60 = _sma(close, 60)
    ema7 = _ema(close, 7)
    ema25 = _ema(close, 25)
    ema99 = _ema(close, 99)

    boll_u, boll_m, boll_l = _boll(close, 20, 2.0)
    sar, sar_dir = _parabolic_sar(high, low)
    vwap = _vwap(ts_ms, high, low, close, volume)
    st, st_dir = _supertrend(high, low, close, 10, 3.0)
    sup, res = _support_resistance(high, low, close, window=5)

    vol_ma5 = _sma(volume, 5)
    vol_ma10 = _sma(volume, 10)
    ema12 = _ema(close, 12)
    ema26 = _ema(close, 26)
    macd_dif = ema12 - ema26
    macd_dea = _ema(macd_dif, 9) if n > 0 else np.array([], dtype=np.float64)
    macd_hist = (macd_dif - macd_dea) * 2.0

    rsi6 = _rsi(close, 6)
    rsi12 = _rsi(close, 12)
    rsi14_arr = _rsi(close, 14)
    rsi24 = _rsi(close, 24)
    kdj_k, kdj_d, kdj_j = _kdj(high, low, close, 9)

    atr14_arr = _atr(high, low, close, 14)
    adx14_arr = _adx(high, low, close, 14)

    chan: ChanAnalysis | None = None
    if n >= 20:
        try:
            ctx = MarketContext(
                inst_id=inst_id,
                ts_ms=ts_ms,
                open=open_,
                high=high,
                low=low,
                close=close,
                volume=volume,
                funding_rate=funding_rate,
            )
            chan = analyze_chan(ctx)
        except Exception:  # noqa: BLE001
            chan = None

    last_close = float(close[-1]) if n > 0 else 0.0
    atr14_v = float(atr14_arr[-1]) if (n > 0 and np.isfinite(atr14_arr[-1])) else 0.0
    atr_pct = (atr14_v / last_close * 100.0) if last_close > 0 else 0.0
    adx14_v = float(adx14_arr[-1]) if (n > 0 and np.isfinite(adx14_arr[-1])) else 0.0
    rsi14_v = float(rsi14_arr[-1]) if (n > 0 and np.isfinite(rsi14_arr[-1])) else 50.0
    boll_w = (
        float((boll_u[-1] - boll_l[-1]) / boll_m[-1] * 100.0)
        if (n > 0 and np.isfinite(boll_u[-1]) and np.isfinite(boll_m[-1]) and boll_m[-1] > 0)
        else 0.0
    )

    if adx14_v >= 25.0:
        regime = "趋势 TREND"
    elif adx14_v > 0 and adx14_v < 18.0:
        regime = "震荡 RANGE"
    else:
        regime = "过渡 TRANSITION"

    if n > 0 and np.isfinite(ema7[-1]) and np.isfinite(ema25[-1]):
        if close[-1] > ema7[-1] > ema25[-1]:
            trend_bias = "多头偏强"
        elif close[-1] < ema7[-1] < ema25[-1]:
            trend_bias = "空头偏强"
        else:
            trend_bias = "中性震荡"
    else:
        trend_bias = "中性震荡"

    chan_parts: list[str] = []
    if chan is not None:
        dir_txt = "向上笔" if chan.latest_stroke_dir > 0 else ("向下笔" if chan.latest_stroke_dir < 0 else "成笔中")
        zs_map = {"ABOVE": "中枢上方", "INSIDE": "中枢震荡", "BELOW": "中枢下方", "NONE": "无中枢"}
        chan_parts.append(f"{dir_txt}·{zs_map.get(chan.price_vs_zs, '')}")
        if chan.divergence == "BULL_DIV":
            chan_parts.append("底背驰")
        elif chan.divergence == "BEAR_DIV":
            chan_parts.append("顶背驰")
        if chan.bs_point != "NONE":
            chan_parts.append(f"信号:{chan.bs_point}")
    chan_text = " ".join(chan_parts) if chan_parts else "— "

    summary = QuantSummary(
        regime=regime,
        trend_bias=trend_bias,
        atr14=atr14_v,
        atr_pct=atr_pct,
        adx14=adx14_v,
        rsi14=rsi14_v,
        boll_width_pct=boll_w,
        chan_text=chan_text,
        nearest_support=sup[0] if sup else None,
        nearest_resistance=res[0] if res else None,
    )

    return ChartIndicators(
        ts_ms=ts_ms,
        end_ms=end_ms,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        ma60=ma60,
        ema7=ema7,
        ema25=ema25,
        ema99=ema99,
        boll_upper=boll_u,
        boll_mid=boll_m,
        boll_lower=boll_l,
        sar=sar,
        sar_dir=sar_dir,
        vwap=vwap,
        supertrend=st,
        supertrend_dir=st_dir,
        support_levels=sup,
        resistance_levels=res,
        chan=chan,
        vol_ma5=vol_ma5,
        vol_ma10=vol_ma10,
        macd_dif=macd_dif,
        macd_dea=macd_dea,
        macd_hist=macd_hist,
        rsi6=rsi6,
        rsi12=rsi12,
        rsi24=rsi24,
        kdj_k=kdj_k,
        kdj_d=kdj_d,
        kdj_j=kdj_j,
        summary=summary,
    )
