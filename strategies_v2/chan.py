"""Programmatic Chan Theory (缠论 / 缠中说禅) analyzer & 1st/2nd/3rd Buy-Sell strategies.

Implements the canonical Chan Theory pipeline (reference: czsc & chan.py):
1. K-line inclusion merging (K线包含关系处理)
2. Top / Bottom fractal detection (顶/底分型识别)
3. Strict Stroke construction (严格成笔, >= 5 merged bars from peak to trough)
4. Pivot / Zhongshu construction (中枢: overlap of 3 consecutive strokes [ZD, ZG])
5. MACD area & peak divergence (动力学背驰对比)
6. 1st / 2nd / 3rd Buy & Sell points (一买一卖 / 二买二卖 / 三买三卖)
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass

import numpy as np

from strategies_v2.base import (
    MarketContext,
    StrategyMeta,
    StrategySignal,
    no_trade,
)


@dataclass
class MergedBar:
    idx: int  # index in merged sequence
    raw_start: int
    raw_end: int
    high: float
    low: float
    direction: int  # +1 up, -1 down


@dataclass(frozen=True)
class Fractal:
    merged_idx: int
    raw_idx: int
    kind: str  # "TOP" | "BOTTOM"
    price: float


@dataclass(frozen=True)
class Stroke:
    start: Fractal
    end: Fractal
    direction: int  # +1 upward stroke (BOTTOM->TOP), -1 downward stroke (TOP->BOTTOM)
    high: float
    low: float
    macd_area: float  # sum of positive (up) or abs negative (down) MACD histogram
    macd_peak: float  # max abs MACD histogram in stroke


@dataclass(frozen=True)
class Zhongshu:
    start_stroke_idx: int
    end_stroke_idx: int
    zg: float  # upper bound of overlap = min(stroke highs)
    zd: float  # lower bound of overlap = max(stroke lows)
    gg: float  # highest high in hub
    dd: float  # lowest low in hub


@dataclass(frozen=True)
class ChanAnalysis:
    merged_count: int
    fractals: tuple[Fractal, ...]
    strokes: tuple[Stroke, ...]
    zhongshus: tuple[Zhongshu, ...]
    latest_stroke_dir: int  # +1 | -1 | 0
    latest_zhongshu: Zhongshu | None
    price_vs_zs: str  # "ABOVE" | "INSIDE" | "BELOW" | "NONE"
    divergence: str  # "BULL_DIV" | "BEAR_DIV" | "NONE"
    bs_point: str  # "1B" | "1S" | "2B" | "2S" | "3B" | "3S" | "NONE"
    bs_detail: str


def merge_inclusions(highs: np.ndarray, lows: np.ndarray) -> list[MergedBar]:
    """Step 1: Eliminate K-line containment along local direction."""
    n = len(highs)
    if n == 0:
        return []
    merged: list[MergedBar] = [
        MergedBar(idx=0, raw_start=0, raw_end=0, high=float(highs[0]), low=float(lows[0]), direction=1)
    ]
    for i in range(1, n):
        hi, lo = float(highs[i]), float(lows[i])
        prev = merged[-1]
        # Inclusion check: one bar completely contains the other
        if (hi <= prev.high and lo >= prev.low) or (hi >= prev.high and lo <= prev.low):
            if prev.direction >= 0:
                prev.high = max(prev.high, hi)
                prev.low = max(prev.low, lo)
            else:
                prev.high = min(prev.high, hi)
                prev.low = min(prev.low, lo)
            prev.raw_end = i
        else:
            direction = 1 if hi > prev.high else -1
            merged.append(
                MergedBar(
                    idx=len(merged),
                    raw_start=i,
                    raw_end=i,
                    high=hi,
                    low=lo,
                    direction=direction,
                )
            )
    return merged


def detect_fractals(merged: list[MergedBar]) -> list[Fractal]:
    """Step 2: Identify strict Top & Bottom fractals (3-bar local extrema)."""
    fractals: list[Fractal] = []
    for i in range(1, len(merged) - 1):
        a, b, c = merged[i - 1], merged[i], merged[i + 1]
        if b.high > a.high and b.high > c.high and b.low > a.low and b.low > c.low:
            fractals.append(Fractal(i, b.raw_end, "TOP", b.high))
        elif b.low < a.low and b.low < c.low and b.high < a.high and b.high < c.high:
            fractals.append(Fractal(i, b.raw_end, "BOTTOM", b.low))
    return fractals


def build_strokes(fractals: list[Fractal], macd_hist: np.ndarray, min_span: int = 4) -> list[Stroke]:
    """Step 3: Build alternating strict strokes (min_span=4 -> >=5 merged bars inclusive)."""
    if len(fractals) < 2:
        return []
    pivots: list[Fractal] = [fractals[0]]
    for fx in fractals[1:]:
        last = pivots[-1]
        if fx.kind == last.kind:
            # Extend extreme in same direction
            if (fx.kind == "TOP" and fx.price > last.price) or (fx.kind == "BOTTOM" and fx.price < last.price):
                pivots[-1] = fx
        else:
            # Opposite fractal: require minimum span & valid price direction
            if fx.merged_idx - last.merged_idx < min_span:
                continue
            if last.kind == "BOTTOM" and fx.price <= last.price:
                continue
            if last.kind == "TOP" and fx.price >= last.price:
                continue
            pivots.append(fx)

    strokes: list[Stroke] = []
    for i in range(len(pivots) - 1):
        s, e = pivots[i], pivots[i + 1]
        direction = 1 if e.kind == "TOP" else -1
        lo_i = max(0, min(s.raw_idx, e.raw_idx))
        hi_i = min(len(macd_hist) - 1, max(s.raw_idx, e.raw_idx))
        seg = macd_hist[lo_i : hi_i + 1]
        seg_valid = seg[~np.isnan(seg)]
        if len(seg_valid) == 0:
            area, peak = 0.0, 0.0
        elif direction == 1:
            pos = seg_valid[seg_valid > 0]
            area = float(np.sum(pos)) if len(pos) else 0.0
            peak = float(np.max(pos)) if len(pos) else 0.0
        else:
            neg = np.abs(seg_valid[seg_valid < 0])
            area = float(np.sum(neg)) if len(neg) else 0.0
            peak = float(np.max(neg)) if len(neg) else 0.0
        strokes.append(
            Stroke(
                start=s,
                end=e,
                direction=direction,
                high=max(s.price, e.price),
                low=min(s.price, e.price),
                macd_area=area,
                macd_peak=peak,
            )
        )
    return strokes


def build_zhongshus(strokes: list[Stroke]) -> list[Zhongshu]:
    """Step 4: Identify Zhongshu (overlapping zone [ZD, ZG] of 3+ consecutive strokes)."""
    zss: list[Zhongshu] = []
    i = 0
    while i + 2 < len(strokes):
        s1, s2, s3 = strokes[i], strokes[i + 1], strokes[i + 2]
        zg = min(s1.high, s2.high, s3.high)
        zd = max(s1.low, s2.low, s3.low)
        if zd < zg:
            gg = max(s1.high, s2.high, s3.high)
            dd = min(s1.low, s2.low, s3.low)
            end_i = i + 2
            # Extend hub as long as subsequent strokes overlap [ZD, ZG]
            j = i + 3
            while j < len(strokes):
                if strokes[j].low <= zg and strokes[j].high >= zd:
                    gg = max(gg, strokes[j].high)
                    dd = min(dd, strokes[j].low)
                    end_i = j
                    j += 1
                else:
                    break
            zss.append(Zhongshu(i, end_i, zg, zd, gg, dd))
            i = end_i + 1
        else:
            i += 1
    return zss


class _ChanPrefixTable:
    """Single-pass O(N) Chan inclusion & fractal prefix index over root high/low arrays."""

    def __init__(self, highs: np.ndarray, lows: np.ndarray) -> None:
        h_l = highs.tolist()
        l_l = lows.tolist()
        n = len(h_l)
        prefix_slot: list[int] = [0] * n
        prefix_tail: list[tuple[int, int, float, float, int]] = [(0, 0, 0.0, 0.0, 1)] * n
        final_bars: list[MergedBar] = []

        if n > 0:
            final_bars.append(
                MergedBar(idx=0, raw_start=0, raw_end=0, high=h_l[0], low=l_l[0], direction=1)
            )
            prefix_slot[0] = 0
            prefix_tail[0] = (0, 0, h_l[0], l_l[0], 1)
            for i in range(1, n):
                hi = h_l[i]
                lo = l_l[i]
                prev = final_bars[-1]
                if (hi <= prev.high and lo >= prev.low) or (hi >= prev.high and lo <= prev.low):
                    if prev.direction >= 0:
                        if hi > prev.high:
                            prev.high = hi
                        if lo > prev.low:
                            prev.low = lo
                    else:
                        if hi < prev.high:
                            prev.high = hi
                        if lo < prev.low:
                            prev.low = lo
                    prev.raw_end = i
                else:
                    direction = 1 if hi > prev.high else -1
                    prev = MergedBar(
                        idx=len(final_bars),
                        raw_start=i,
                        raw_end=i,
                        high=hi,
                        low=lo,
                        direction=direction,
                    )
                    final_bars.append(prev)
                prefix_slot[i] = prev.idx
                prefix_tail[i] = (prev.raw_start, prev.raw_end, prev.high, prev.low, prev.direction)

        all_fractals: list[Fractal] = []
        fractal_m_idx: list[int] = []
        for i in range(1, len(final_bars) - 1):
            a, b, c = final_bars[i - 1], final_bars[i], final_bars[i + 1]
            if b.high > a.high and b.high > c.high and b.low > a.low and b.low > c.low:
                all_fractals.append(Fractal(i, b.raw_end, "TOP", b.high))
                fractal_m_idx.append(i)
            elif b.low < a.low and b.low < c.low and b.high < a.high and b.high < c.high:
                all_fractals.append(Fractal(i, b.raw_end, "BOTTOM", b.low))
                fractal_m_idx.append(i)

        self.prefix_slot = prefix_slot
        self.prefix_tail = prefix_tail
        self.final_bars = final_bars
        self.all_fractals = all_fractals
        self.fractal_m_idx = fractal_m_idx

    def fractals_for_prefix(self, n_bars: int) -> tuple[int, list[Fractal]]:
        if n_bars <= 0:
            return 0, []
        slot = self.prefix_slot[n_bars - 1]
        merged_count = slot + 1
        if slot < 2:
            return merged_count, []
        cut = bisect_right(self.fractal_m_idx, slot - 2)
        fractals = self.all_fractals[:cut]
        a = self.final_bars[slot - 2]
        b = self.final_bars[slot - 1]
        _, _, c_hi, c_lo, _ = self.prefix_tail[n_bars - 1]
        if b.high > a.high and b.high > c_hi and b.low > a.low and b.low > c_lo:
            fractals.append(Fractal(slot - 1, b.raw_end, "TOP", b.high))
        elif b.low < a.low and b.low < c_lo and b.high < a.high and b.high < c_hi:
            fractals.append(Fractal(slot - 1, b.raw_end, "BOTTOM", b.low))
        return merged_count, fractals


def _build_strokes_fast(
    fractals: list[Fractal], hist_list: list[float], n_bars: int, min_span: int = 4
) -> list[Stroke]:
    """Fast scalar implementation matching build_strokes with cached MACD list."""
    if len(fractals) < 2:
        return []
    pivots: list[Fractal] = [fractals[0]]
    for fx in fractals[1:]:
        last = pivots[-1]
        if fx.kind == last.kind:
            if (fx.kind == "TOP" and fx.price > last.price) or (
                fx.kind == "BOTTOM" and fx.price < last.price
            ):
                pivots[-1] = fx
        else:
            if fx.merged_idx - last.merged_idx < min_span:
                continue
            if last.kind == "BOTTOM" and fx.price <= last.price:
                continue
            if last.kind == "TOP" and fx.price >= last.price:
                continue
            pivots.append(fx)

    max_hi = n_bars - 1
    strokes: list[Stroke] = []
    for i in range(len(pivots) - 1):
        s, e = pivots[i], pivots[i + 1]
        direction = 1 if e.kind == "TOP" else -1
        lo_i = max(0, min(s.raw_idx, e.raw_idx))
        hi_i = min(max_hi, max(s.raw_idx, e.raw_idx))
        area = 0.0
        peak = 0.0
        if direction == 1:
            for v in hist_list[lo_i : hi_i + 1]:
                if v == v and v > 0.0:
                    area += v
                    if v > peak:
                        peak = v
        else:
            for v in hist_list[lo_i : hi_i + 1]:
                if v == v and v < 0.0:
                    av = -v
                    area += av
                    if av > peak:
                        peak = av
        strokes.append(
            Stroke(
                start=s,
                end=e,
                direction=direction,
                high=max(s.price, e.price),
                low=min(s.price, e.price),
                macd_area=area,
                macd_peak=peak,
            )
        )
    return strokes


def analyze_chan(ctx: MarketContext, min_span: int = 4) -> ChanAnalysis:
    """Run full causal Chan Theory analysis up to the latest closed bar."""
    if ctx.n < 40:
        return ChanAnalysis(0, (), (), (), 0, None, "NONE", "NONE", "NONE", "K线不足")

    ind_cache = ctx._get_cache()
    chan_key = ("chan", ctx.n, min_span)
    cached_res = ind_cache.get(chan_key)
    if cached_res is not None:
        return cached_res

    def _compute_chan() -> ChanAnalysis:
        prefix_tbl: _ChanPrefixTable = ind_cache.get_or_compute(
            "_chan_prefix_table",
            lambda: _ChanPrefixTable(ind_cache.high, ind_cache.low),
        )
        _, _, hist = ctx.macd()
        root_macd = ind_cache.get(("macd", 12, 26, 9))
        hist_list: list[float] = ind_cache.get_or_compute(
            "_macd_hist_list",
            lambda: root_macd[2].tolist() if root_macd is not None else hist.tolist(),
        )
        merged_count, fractals = prefix_tbl.fractals_for_prefix(ctx.n)
        strokes = _build_strokes_fast(fractals, hist_list, ctx.n, min_span=min_span)
        zss = build_zhongshus(strokes)

        last_close = float(ctx.close[-1])
        last_stroke = strokes[-1] if strokes else None
        last_zs = zss[-1] if zss else None

        price_vs_zs = "NONE"
        if last_zs is not None:
            if last_close > last_zs.zg:
                price_vs_zs = "ABOVE"
            elif last_close < last_zs.zd:
                price_vs_zs = "BELOW"
            else:
                price_vs_zs = "INSIDE"

        divergence = "NONE"
        bs_point = "NONE"
        bs_detail = "无明确缠论买卖点"

        # Recency check: latest pivot should be fresh (within last 6 raw bars) to be actionable
        fresh_bars = 6
        if last_stroke is not None and (ctx.n - 1 - last_stroke.end.raw_idx) <= fresh_bars:
            # 1) Check 3rd Buy / 3rd Sell (三买/三卖): pullback after leaving Zhongshu stays outside [ZD, ZG]
            if last_zs is not None and len(strokes) >= last_zs.end_stroke_idx + 3:
                leave = strokes[last_zs.end_stroke_idx + 1]
                pullback = strokes[last_zs.end_stroke_idx + 2]
                if pullback is last_stroke:
                    if leave.direction == 1 and pullback.direction == -1 and pullback.low > last_zs.zg:
                        bs_point = "3B"
                        bs_detail = f"缠论三买：突破中枢ZG({last_zs.zg:.4f})后回踩低点({pullback.low:.4f})不回中枢"
                    elif leave.direction == -1 and pullback.direction == 1 and pullback.high < last_zs.zd:
                        bs_point = "3S"
                        bs_detail = f"缠论三卖：跌破中枢ZD({last_zs.zd:.4f})后反抽高点({pullback.high:.4f})不回中枢"

            # 2) Check 1st Buy / 1st Sell (一买/一卖): new extreme leaving hub + MACD divergence
            if bs_point == "NONE" and last_zs is not None and len(strokes) >= 3:
                enter_idx = max(0, last_zs.start_stroke_idx - 1)
                enter = strokes[enter_idx]
                if last_stroke.direction == -1 and enter.direction == -1:
                    if last_stroke.low < last_zs.dd and last_stroke.low < enter.low:
                        if enter.macd_area > 0 and (
                            last_stroke.macd_area < enter.macd_area * 0.85
                            or last_stroke.macd_peak < enter.macd_peak * 0.85
                        ):
                            divergence = "BULL_DIV"
                            bs_point = "1B"
                            bs_detail = (
                                f"缠论一买：跌破中枢新低({last_stroke.low:.4f})且MACD面积背驰"
                                f"({last_stroke.macd_area:.2f}<{enter.macd_area:.2f})"
                            )
                elif last_stroke.direction == 1 and enter.direction == 1:
                    if last_stroke.high > last_zs.gg and last_stroke.high > enter.high:
                        if enter.macd_area > 0 and (
                            last_stroke.macd_area < enter.macd_area * 0.85
                            or last_stroke.macd_peak < enter.macd_peak * 0.85
                        ):
                            divergence = "BEAR_DIV"
                            bs_point = "1S"
                            bs_detail = (
                                f"缠论一卖：突破中枢新高({last_stroke.high:.4f})且MACD面积背驰"
                                f"({last_stroke.macd_area:.2f}<{enter.macd_area:.2f})"
                            )

            # 3) Check 2nd Buy / 2nd Sell (二买/二卖): higher low after down-up / lower high after up-down
            # Require tighter recency (<=3 bars), healthy retracement (18%..82%), and genuine MACD deceleration
            if bs_point == "NONE" and len(strokes) >= 3 and (ctx.n - 1 - last_stroke.end.raw_idx) <= 3:
                s_prev2, s_prev1, s_cur = strokes[-3], strokes[-2], strokes[-1]
                prev1_span = max(1e-12, s_prev1.high - s_prev1.low)
                # 2B: down stroke (low L1) -> up stroke -> down stroke (low L2 > L1)
                if (
                    s_prev2.direction == -1
                    and s_prev1.direction == 1
                    and s_cur.direction == -1
                    and s_cur.low > s_prev2.low
                    and s_cur.low < s_prev1.high
                ):
                    retr = (s_prev1.high - s_cur.low) / prev1_span
                    if 0.22 <= retr <= 0.72 and s_cur.macd_area <= s_prev2.macd_area * 0.78:
                        bs_point = "2B"
                        bs_detail = f"缠论二买：回踩低点({s_cur.low:.4f})不破前低({s_prev2.low:.4f})，动能收敛底分型确认"
                # 2S: up stroke (high H1) -> down stroke -> up stroke (high H2 < H1)
                elif (
                    s_prev2.direction == 1
                    and s_prev1.direction == -1
                    and s_cur.direction == 1
                    and s_cur.high < s_prev2.high
                    and s_cur.high > s_prev1.low
                ):
                    retr = (s_cur.high - s_prev1.low) / prev1_span
                    if 0.22 <= retr <= 0.72 and s_cur.macd_area <= s_prev2.macd_area * 0.78:
                        bs_point = "2S"
                        bs_detail = f"缠论二卖：反弹高点({s_cur.high:.4f})不破前高({s_prev2.high:.4f})，动能收敛顶分型确认"

        return ChanAnalysis(
            merged_count=merged_count,
            fractals=tuple(fractals[-12:]),
            strokes=tuple(strokes[-12:]),
            zhongshus=tuple(zss[-4:]),
            latest_stroke_dir=last_stroke.direction if last_stroke else 0,
            latest_zhongshu=last_zs,
            price_vs_zs=price_vs_zs,
            divergence=divergence,
            bs_point=bs_point,
            bs_detail=bs_detail,
        )

    return ind_cache.get_or_compute(chan_key, _compute_chan)


class ChanFirstBSStrategy:
    meta = StrategyMeta(
        strategy_id="CHAN_001_FIRST_BS",
        catalog_ref="CHAN-001",
        name="缠论一类买卖点（中枢背驰反转）",
        family="缠论",
        preferred_regimes=("RANGE", "TRANSITION"),
        min_bars=80,
        description="离开中枢创新低/新高且MACD面积背驰，经底/顶分型确认反转入场",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        ch = analyze_chan(ctx)
        a = ctx.atr(14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        c = float(ctx.close[-1])
        if ch.bs_point == "1B" and ch.strokes and ctx.close[-1] > ctx.open[-1]:
            sl = min(ch.strokes[-1].low - 0.35 * a, c - 1.4 * a)
            tp = ch.latest_zhongshu.zg if ch.latest_zhongshu and ch.latest_zhongshu.zg > c + 1.2 * (c - sl) else c + 2.0 * (c - sl)
            return StrategySignal(self.meta.strategy_id, "LONG", 0.80, c, sl, tp, 24, ch.bs_detail)
        if ch.bs_point == "1S" and ch.strokes and ctx.close[-1] < ctx.open[-1]:
            sl = max(ch.strokes[-1].high + 0.35 * a, c + 1.4 * a)
            tp = ch.latest_zhongshu.zd if ch.latest_zhongshu and ch.latest_zhongshu.zd < c - 1.2 * (sl - c) else c - 2.0 * (sl - c)
            return StrategySignal(self.meta.strategy_id, "SHORT", 0.80, c, sl, tp, 24, ch.bs_detail)
        return no_trade(self.meta.strategy_id, f"NO_1BS ({ch.bs_point})")


class ChanSecondBSStrategy:
    meta = StrategyMeta(
        strategy_id="CHAN_002_SECOND_BS",
        catalog_ref="CHAN-002",
        name="缠论二类买卖点（回踩不破确认）",
        family="缠论",
        preferred_regimes=("TREND",),
        min_bars=80,
        description="趋势市次级回踩不破前低/反弹不破前高，站回EMA20/EMA50且放量强K确认后顺势入场",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        ch = analyze_chan(ctx)
        a = ctx.atr(14)[-1]
        e20 = ctx.ema(20)[-1]
        e50 = ctx.ema(50)[-1]
        adx_val = ctx.adx_di(14)[0][-1]
        if any(np.isnan(x) for x in (a, e20, e50, adx_val)) or a <= 0 or adx_val < 16.0:
            return no_trade(self.meta.strategy_id, "ATR_OR_CHOP_NA")
        c = float(ctx.close[-1])
        o = float(ctx.open[-1])
        rng = max(float(ctx.high[-1] - ctx.low[-1]), 1e-12)
        vol_avg = float(np.mean(ctx.volume[-21:-1])) if ctx.n >= 22 else 0.0
        vol_ok = vol_avg <= 0 or float(ctx.volume[-1]) >= 1.05 * vol_avg
        if ch.bs_point == "2B" and len(ch.strokes) >= 3:
            s_prev2, s_prev1, s_cur = ch.strokes[-3], ch.strokes[-2], ch.strokes[-1]
            # Require significant prior impulse + EMA20 reclaim & EMA50 support + bullish volume confirmation
            if (
                (s_prev1.high - s_prev1.low) >= 2.1 * a
                and c > o
                and (c - o) >= 0.30 * a
                and (c - float(ctx.low[-1])) / rng >= 0.60
                and s_cur.low < c <= s_cur.low + 1.8 * a
                and c > float(e20)
                and float(e20) >= float(e50) - 0.35 * a
                and c >= float(e50)
                and vol_ok
            ):
                sl = min(s_cur.low - 0.40 * a, c - 1.65 * a)
                if c - sl > 3.2 * a:
                    sl = max(s_prev2.low - 0.25 * a, c - 2.6 * a)
                tp = c + 2.1 * (c - sl)
                return StrategySignal(self.meta.strategy_id, "LONG", 0.72, c, sl, tp, 24, ch.bs_detail)
        if ch.bs_point == "2S" and len(ch.strokes) >= 3:
            s_prev2, s_prev1, s_cur = ch.strokes[-3], ch.strokes[-2], ch.strokes[-1]
            if (
                (s_prev1.high - s_prev1.low) >= 2.1 * a
                and c < o
                and (o - c) >= 0.30 * a
                and (float(ctx.high[-1]) - c) / rng >= 0.60
                and s_cur.high - 1.8 * a <= c < s_cur.high
                and c < float(e20)
                and float(e20) <= float(e50) + 0.35 * a
                and c <= float(e50)
                and vol_ok
            ):
                sl = max(s_cur.high + 0.40 * a, c + 1.65 * a)
                if sl - c > 3.2 * a:
                    sl = min(s_prev2.high + 0.25 * a, c + 2.6 * a)
                tp = c - 2.1 * (sl - c)
                return StrategySignal(self.meta.strategy_id, "SHORT", 0.72, c, sl, tp, 24, ch.bs_detail)
        return no_trade(self.meta.strategy_id, f"NO_2BS ({ch.bs_point})")


class ChanThirdBSStrategy:
    meta = StrategyMeta(
        strategy_id="CHAN_003_THIRD_BS",
        catalog_ref="CHAN-003",
        name="缠论三类买卖点（中枢突破回踩）",
        family="缠论",
        preferred_regimes=("TREND", "SQUEEZE"),
        min_bars=80,
        description="强势离开中枢后回踩不回中枢区间[ZD,ZG]，捕捉主升/主跌段",
    )

    def evaluate(self, ctx: MarketContext) -> StrategySignal:
        if ctx.n < self.meta.min_bars:
            return no_trade(self.meta.strategy_id, "WARMUP")
        ch = analyze_chan(ctx)
        a = ctx.atr(14)[-1]
        if np.isnan(a) or a <= 0:
            return no_trade(self.meta.strategy_id, "ATR_NA")
        c = float(ctx.close[-1])
        if ch.bs_point == "3B" and ch.latest_zhongshu:
            sl = min(ch.latest_zhongshu.zg - 0.2 * a, c - 1.2 * a)
            tp = c + 2.5 * (c - sl)
            return StrategySignal(self.meta.strategy_id, "LONG", 0.85, c, sl, tp, 30, ch.bs_detail)
        if ch.bs_point == "3S" and ch.latest_zhongshu:
            sl = max(ch.latest_zhongshu.zd + 0.2 * a, c + 1.2 * a)
            tp = c - 2.5 * (sl - c)
            return StrategySignal(self.meta.strategy_id, "SHORT", 0.85, c, sl, tp, 30, ch.bs_detail)
        return no_trade(self.meta.strategy_id, f"NO_3BS ({ch.bs_point})")
