"""Regression and parity tests for causal caching, multi-process compute pool, and parquet caching."""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from app import perf_engine
from data.catalog_optimizer import build_or_load_coin_catalog, load_coin_month_5m_bundle
from research.random_backtest_v2 import RandomBacktestConfig, run_random_blind_backtest
from strategies_v2.base import (
    MarketContext,
    adx_di,
    atr,
    bollinger,
    ema,
    keltner,
    macd,
    rolling_vwap,
    rsi,
    sma,
    supertrend,
    true_range,
)
from strategies_v2.chan import (
    analyze_chan,
    build_strokes,
    build_zhongshus,
    detect_fractals,
    merge_inclusions,
)
from trader.compute_pool import shutdown_process_pool
from validation_core.contracts import Bar
from validation_strategies.p01 import atr_adx


def _make_synthetic_ctx(n: int = 260) -> MarketContext:
    idx = np.arange(n, dtype=np.float64)
    close = 100.0 + 0.06 * idx + 3.5 * np.sin(idx / 6.0) + 1.4 * np.cos(idx / 2.7)
    open_ = np.roll(close, 1)
    open_[0] = close[0] - 0.2
    spread = 0.45 + 0.25 * np.abs(np.sin(idx / 3.5))
    high = np.maximum(open_, close) + spread
    low = np.maximum(1.0, np.minimum(open_, close) - spread * 0.9)
    vol = 900.0 + 450.0 * np.abs(np.cos(idx / 4.1))
    ts = 1_760_000_000_000 + np.arange(n, dtype=np.int64) * 300_000
    return MarketContext(
        inst_id="BTCUSDT",
        ts_ms=ts,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=vol,
    )


def _write_synthetic_5m_month(
    store_dir: Path,
    symbol: str,
    month: str,
    *,
    base_px: float,
    trend_slope: float,
) -> Path:
    y, m = int(month[:4]), int(month[5:7])
    n = 900
    start = datetime(y, m, 1, 0, 0, tzinfo=UTC)
    times = pd.date_range(start, periods=n, freq="5min", tz=UTC)
    i = np.arange(n, dtype=np.float64)
    close = base_px + trend_slope * i + (base_px * 0.015) * np.sin(i / 5.0)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    high = np.maximum(open_, close) + base_px * 0.004
    low = np.minimum(open_, close) - base_px * 0.004
    vol = 1000.0 + 300.0 * np.abs(np.cos(i / 4.0))

    df = pd.DataFrame(
        {
            "open_time": times,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
            "quote_volume": vol * close,
            "trades": 120,
            "taker_buy_volume": vol * 0.52,
            "taker_buy_quote_volume": vol * close * 0.52,
        }
    )
    t_dir = store_dir / "binance_um" / "trade" / symbol / "5m"
    t_dir.mkdir(parents=True, exist_ok=True)
    out_path = t_dir / f"{month}.parquet"
    df.to_parquet(out_path, index=False)

    m_dir = store_dir / "binance_um" / "mark" / symbol / "5m"
    m_dir.mkdir(parents=True, exist_ok=True)
    df[["open_time", "open", "high", "low", "close"]].to_parquet(m_dir / f"{month}.parquet", index=False)

    ft = pd.date_range(start, periods=9, freq="8h", tz=UTC)
    fdf = pd.DataFrame({"funding_time": ft, "funding_interval_hours": 8, "funding_rate": 0.0001})
    f_dir = store_dir / "binance_um" / "funding" / symbol
    f_dir.mkdir(parents=True, exist_ok=True)
    fdf.to_parquet(f_dir / f"{month}.parquet", index=False)
    return out_path


def test_causal_indicator_cache_exact_prefix_equivalence() -> None:
    ctx = _make_synthetic_ctx(260)
    # Warm up on full context first to simulate root cache populated before slice queries
    _ = (
        ctx.sma(20),
        ctx.ema(12),
        ctx.true_range(),
        ctx.atr(14),
        ctx.adx_di(14),
        ctx.rsi(14),
        ctx.macd(12, 26, 9),
        ctx.bollinger(20, 2.0),
        ctx.keltner(20, 1.5),
        ctx.rolling_vwap(48),
        ctx.supertrend(10, 2.8),
    )

    for k in (10, 16, 20, 30, 50, 80, 150, 260):
        sub = ctx.slice_prefix(k)
        h, lo, c, v = sub.high, sub.low, sub.close, sub.volume

        np.testing.assert_allclose(sub.sma(20), sma(c, 20), rtol=1e-12, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(sub.ema(12), ema(c, 12), rtol=1e-12, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(
            sub.true_range(), true_range(h, lo, c), rtol=1e-12, atol=1e-12, equal_nan=True
        )
        np.testing.assert_allclose(sub.atr(14), atr(h, lo, c, 14), rtol=1e-12, atol=1e-12, equal_nan=True)

        c_adx, c_pdi, c_mdi = sub.adx_di(14)
        u_adx, u_pdi, u_mdi = adx_di(h, lo, c, 14)
        np.testing.assert_allclose(c_adx, u_adx, rtol=1e-12, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(c_pdi, u_pdi, rtol=1e-12, atol=1e-12, equal_nan=True)
        np.testing.assert_allclose(c_mdi, u_mdi, rtol=1e-12, atol=1e-12, equal_nan=True)

        np.testing.assert_allclose(sub.rsi(14), rsi(c, 14), rtol=1e-12, atol=1e-12, equal_nan=True)

        for got, exp in zip(sub.macd(12, 26, 9), macd(c, 12, 26, 9), strict=True):
            np.testing.assert_allclose(got, exp, rtol=1e-12, atol=1e-12, equal_nan=True)

        for got, exp in zip(sub.bollinger(20, 2.0), bollinger(c, 20, 2.0), strict=True):
            np.testing.assert_allclose(got, exp, rtol=1e-12, atol=1e-12, equal_nan=True)

        for got, exp in zip(sub.keltner(20, 1.5), keltner(h, lo, c, 20, 1.5), strict=True):
            np.testing.assert_allclose(got, exp, rtol=1e-12, atol=1e-12, equal_nan=True)

        np.testing.assert_allclose(
            sub.rolling_vwap(48),
            rolling_vwap(h, lo, c, v, 48),
            rtol=1e-12,
            atol=1e-12,
            equal_nan=True,
        )

        st_l_c, st_d_c = sub.supertrend(10, 2.8)
        st_l_u, st_d_u = supertrend(h, lo, c, 10, 2.8)
        np.testing.assert_allclose(st_l_c, st_l_u, rtol=1e-12, atol=1e-12, equal_nan=True)
        assert np.array_equal(st_d_c, st_d_u)


def test_chan_incremental_prefix_equivalence() -> None:
    ctx = _make_synthetic_ctx(260)
    _ = analyze_chan(ctx)

    for k in (40, 55, 80, 120, 180, 240, 260):
        sub = ctx.slice_prefix(k)
        cached = analyze_chan(sub)

        # Uncached ground-truth directly from raw prefix primitives
        fresh = MarketContext(
            inst_id=sub.inst_id,
            ts_ms=sub.ts_ms.copy(),
            open=sub.open.copy(),
            high=sub.high.copy(),
            low=sub.low.copy(),
            close=sub.close.copy(),
            volume=sub.volume.copy(),
        )
        _, _, hist = macd(fresh.close)
        merged = merge_inclusions(fresh.high, fresh.low)
        fractals = detect_fractals(merged)
        strokes = build_strokes(fractals, hist, min_span=4)
        zss = build_zhongshus(strokes)

        assert cached.merged_count == len(merged)
        assert cached.fractals == tuple(fractals[-12:])
        assert len(cached.strokes) == len(strokes[-12:])
        for cs, rs in zip(cached.strokes, strokes[-12:], strict=True):
            assert cs.start == rs.start
            assert cs.end == rs.end
            assert cs.direction == rs.direction
            assert math.isclose(cs.macd_area, rs.macd_area, rel_tol=1e-12, abs_tol=1e-12)
            assert math.isclose(cs.macd_peak, rs.macd_peak, rel_tol=1e-12, abs_tol=1e-12)
        assert len(cached.zhongshus) == len(zss[-4:])
        for cz, rz in zip(cached.zhongshus, zss[-4:], strict=True):
            assert (cz.start_stroke_idx, cz.end_stroke_idx, cz.zg, cz.zd, cz.gg, cz.dd) == (
                rz.start_stroke_idx,
                rz.end_stroke_idx,
                rz.zg,
                rz.zd,
                rz.gg,
                rz.dd,
            )

        raw_analyzed = analyze_chan(fresh)
        assert cached.bs_point == raw_analyzed.bs_point
        assert cached.divergence == raw_analyzed.divergence
        assert cached.price_vs_zs == raw_analyzed.price_vs_zs


def test_p01_atr_adx_lru_cache_returns_isolated_lists() -> None:
    bars_list: list[Bar] = []
    t0 = 1_760_000_000_000
    for i in range(60):
        px = Decimal(f"{100 + i * 0.25:.4f}")
        bars_list.append(
            Bar(
                start_ms=t0 + i * 300_000,
                end_ms=t0 + (i + 1) * 300_000,
                open=px,
                high=px + Decimal("0.5"),
                low=px - Decimal("0.5"),
                close=px + Decimal("0.1"),
                volume=Decimal("1000"),
                available_at_ms=t0 + (i + 1) * 300_000,
            )
        )
    bars_tuple = tuple(bars_list)

    a1, d1 = atr_adx(bars_tuple, 14)
    a2, d2 = atr_adx(bars_tuple, 14)
    assert a1 == a2 and d1 == d2

    # Mutate caller lists and ensure cache stays intact and matches list input
    a1[20] = Decimal("-999")
    d1[35] = Decimal("-999")
    a3, d3 = atr_adx(bars_list, 14)
    assert a3 == a2
    assert d3 == d2


def test_recommended_process_workers_monotonicity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path))
    monkeypatch.setattr(perf_engine, "_CACHED_PROFILE", None)
    hw = perf_engine.detect_hardware()
    _ = perf_engine.sample_system_load(force=True)
    counts = [perf_engine.recommended_process_workers(p) for p in ("eco", "auto", "boost", "turbo", "max")]
    assert 1 <= counts[0] <= counts[1] <= counts[2] <= counts[3] <= counts[4] <= hw.logical_cores


def test_multiprocess_vs_singleprocess_blind_backtest_parity(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CRYPTOQUANT_SETTINGS_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CRYPTOQUANT_RUNTIME_DIR", str(tmp_path / "rt"))
    store = tmp_path / "store"
    for m in ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"):
        _write_synthetic_5m_month(store, "BTCUSDT", m, base_px=60000.0, trend_slope=10.0)
        _write_synthetic_5m_month(store, "ETHUSDT", m, base_px=3000.0, trend_slope=0.8)
        _write_synthetic_5m_month(store, "SOLUSDT", m, base_px=150.0, trend_slope=0.05)
    build_or_load_coin_catalog(store, force_rebuild=True)

    cfg = RandomBacktestConfig(
        generation_id="gen_2",
        pool_mode="MAINSTREAM_ONLY",
        coin_count=3,
        segments_per_coin=2,
        first_month="2026-01",
        last_month="2026-06",
        forward_hours=4,
        seed=2026,
        store_dir=store,
        hub_dir=tmp_path / "rt" / "hub",
        record_to_hub=False,
    )

    try:
        monkeypatch.setenv("CRYPTOQUANT_DISABLE_MP", "1")
        res_seq = run_random_blind_backtest(cfg)

        monkeypatch.delenv("CRYPTOQUANT_DISABLE_MP", raising=False)
        res_mp = run_random_blind_backtest(cfg)
    finally:
        shutdown_process_pool()

    assert res_seq["summary"]["errors"] == []
    assert res_mp["summary"]["errors"] == []
    assert len(res_seq["cases"]) == 6
    assert len(res_mp["cases"]) == 6
    assert res_mp["summary"]["traded_cases"] == res_seq["summary"]["traded_cases"]
    assert res_mp["summary"]["win_rate"] == res_seq["summary"]["win_rate"]
    assert res_mp["summary"]["avg_r"] == res_seq["summary"]["avg_r"]

    for c_mp, c_seq in zip(res_mp["cases"], res_seq["cases"], strict=True):
        assert (c_mp["case_id"], c_mp["final_decision"], c_mp["exit_reason"], c_mp["net_r"]) == (
            c_seq["case_id"],
            c_seq["final_decision"],
            c_seq["exit_reason"],
            c_seq["net_r"],
        )


def test_parquet_bundle_cache_invalidates_on_mtime_change(tmp_path: Path) -> None:
    store = tmp_path / "store"
    _write_synthetic_5m_month(store, "BTCUSDT", "2026-01", base_px=60000.0, trend_slope=10.0)
    cur_path = _write_synthetic_5m_month(store, "BTCUSDT", "2026-02", base_px=61000.0, trend_slope=10.0)

    b1 = load_coin_month_5m_bundle("BTCUSDT", "2026-02", store, prev_month_warmup=60)
    b2 = load_coin_month_5m_bundle("BTCUSDT", "2026-02", store, prev_month_warmup=60)
    assert np.array_equal(b1["close"], b2["close"])
    assert not b1["close"].flags.writeable

    prev_mtime_ns = cur_path.stat().st_mtime_ns
    _write_synthetic_5m_month(store, "BTCUSDT", "2026-02", base_px=66000.0, trend_slope=10.0)
    if cur_path.stat().st_mtime_ns == prev_mtime_ns:
        new_ns = prev_mtime_ns + 1_000_000_000
        os.utime(cur_path, ns=(new_ns, new_ns))

    b3 = load_coin_month_5m_bundle("BTCUSDT", "2026-02", store, prev_month_warmup=60)
    assert float(b3["close"][-1]) > float(b1["close"][-1]) + 4000.0
