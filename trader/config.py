"""User-selectable trading & risk settings, aligned with OKX App controls."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from trader.trading_modes import DEFAULT_TRADING_MODE_ID, TRADING_MODE_IDS

REPO_ROOT = Path(__file__).resolve().parents[1]


def _default_settings_path() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_SETTINGS_DIR"):
        return Path(env_dir) / "trader_settings.json"
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Settings" / "trader_settings.json"
    return REPO_ROOT / "config" / "trader_settings.json"


def _default_runtime_dir() -> Path:
    if env_dir := os.environ.get("CRYPTOQUANT_RUNTIME_DIR"):
        return Path(env_dir)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "Runtime"
    return REPO_ROOT / "data_runtime"


DEFAULT_SETTINGS_PATH = _default_settings_path()
DEFAULT_RUNTIME_DIR = _default_runtime_dir()

ALL_STRATEGY_IDS: tuple[str, ...] = (
    "P01_DUAL_5M",
    "STR004_TREND_PULLBACK_5M_RESEARCH",
    "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
    "STR011_RANGE_5M_RESEARCH",
    "STR017_FALSE_BREAK_15M_RESEARCH",
    "STR023_NR7_BREAKOUT_5M_RESEARCH",
    "STR036_SHORT_HORIZON_5M_RESEARCH",
)

# Fast strategies need <= 200 bars (~1 API call per symbol).
# P01_DUAL_5M needs 6048 5m bars (21 days), enabled on demand or with cache.
DEFAULT_ENABLED_STRATEGIES: list[str] = [
    "STR004_TREND_PULLBACK_5M_RESEARCH",
    "STR005_BREAKOUT_PULLBACK_5M_RESEARCH",
    "STR011_RANGE_5M_RESEARCH",
    "STR017_FALSE_BREAK_15M_RESEARCH",
    "STR023_NR7_BREAKOUT_5M_RESEARCH",
    "STR036_SHORT_HORIZON_5M_RESEARCH",
]


@dataclass
class TraderSettings:
    """All trading & risk options controlled by the user."""

    # Environment: "demo" (OKX simulated trading) or "live" (real funds, explicit confirmation)
    mode: str = "demo"

    # OKX App-aligned contract & order controls
    margin_mode: str = "isolated"  # "isolated" | "cross"
    leverage_mode: str = "dynamic"  # "dynamic" (智能动态杠杆·不超过上限) | "fixed" (固定杠杆)
    leverage: int = 3  # 1 .. 100 (固定倍数 或 动态杠杆上限)
    pos_mode: str = "auto"  # "auto" | "net" | "long_short"
    order_type: str = "market"  # "market" | "limit"

    # Position sizing
    sizing_mode: str = "risk_pct"  # "risk_pct" | "fixed_usdt"
    risk_pct: float = 1.0  # % of account equity risked to stop-loss
    fixed_margin_usdt: float = 20.0  # margin USDT per trade when sizing_mode == "fixed_usdt"
    max_order_notional_usdt: float = 0.0  # 0 = unlimited (bounded by available margin)

    # Exchange-side protection & exit automation
    use_smart_exit: bool = True  # True: 智能自适应止盈止损(自适应TP+手续费门槛+保本锁+ATR追踪); False: 手动止盈止损
    manual_sl_pct: float = 1.5  # 手动止损幅度(%), use_smart_exit=False 时生效; 0.0=沿用策略止损
    manual_tp_pct: float = 3.0  # 手动止盈幅度(%), use_smart_exit=False 时生效; 0.0=沿用策略止盈
    attach_sl: bool = True  # attach reduce-only stop-loss at order placement
    attach_tp: bool = True  # attach reduce-only take-profit from strategy target_r
    enable_adaptive_exit: bool = True  # per-coin adaptive TP/SL calibration + fee floor
    min_fee_multiple: float = 4.0  # TP move must cover >= N * round-trip fee+slippage (~0.56%)
    enable_breakeven: bool = True  # move protection to breakeven+fee once profit >= breakeven_trigger_r
    breakeven_trigger_r: float = 0.8
    enable_trailing_tp: bool = True  # adaptive ATR trailing take-profit once profit >= trailing_trigger_r
    trailing_trigger_r: float = 1.1
    enable_hold_timeout: bool = True  # close when strategy hold_ms expires
    enable_stagnation_exit: bool = True  # close when position stalls past stagnation_ms
    enable_signal_exit: bool = True  # close on strategy signal_exit trigger

    # Portfolio & optional risk circuit toggles (off by default unless user enables)
    max_positions: int = 3
    one_position_per_symbol: bool = True
    check_sl_before_liq: bool = True
    auto_adjust_leverage: bool = True  # auto step-down leverage when stop distance exceeds liquidation at max lev
    daily_loss_stop_enabled: bool = False
    daily_loss_limit_pct: float = 3.0
    consec_loss_stop_enabled: bool = False
    consec_loss_limit: int = 5

    # Universe & strategy selection
    quant_generation: str = "gen_2"  # active strategy generation ID from config/quant_generations.json
    trading_mode: str = DEFAULT_TRADING_MODE_ID  # trading rhythm mode from trader/trading_modes.py
    selection_mode: str = "adaptive"  # "adaptive" (per-coin quant profiler + walk-forward) | "classic"
    adaptive_top_k: int = 0  # 0 = dynamic per-coin count (0..8); 1..10 = fixed count override
    adaptive_lookback_bars: int = 144  # recent 5m bars (12h) used for rolling walk-forward scoring
    adaptive_rescan_min: int = 15  # full walk-forward rescan interval (early trigger on regime/vol shift)
    fixed_symbols: list[str] = field(default_factory=lambda: ["BTC-USDT-SWAP", "ETH-USDT-SWAP"])
    top_volume_n: int = 10  # auto-add top N 24h volume USDT-SWAP contracts
    enabled_strategies: list[str] = field(default_factory=lambda: list(DEFAULT_ENABLED_STRATEGIES))
    use_regime_routing: bool = True  # True: route via regime.py + selector.py; False: first signal

    # Loop cadence
    poll_interval_sec: int = 15
    universe_refresh_min: int = 15

    def validate(self) -> None:
        if self.mode not in {"demo", "live"}:
            raise ValueError(f"Invalid mode: {self.mode}")
        if self.margin_mode not in {"isolated", "cross"}:
            raise ValueError(f"Invalid margin_mode: {self.margin_mode}")
        if self.leverage_mode not in {"dynamic", "fixed"}:
            raise ValueError(f"Invalid leverage_mode: {self.leverage_mode}")
        if not 1 <= int(self.leverage) <= 100:
            raise ValueError(f"Leverage must be 1..100, got {self.leverage}")
        if self.pos_mode not in {"auto", "net", "long_short"}:
            raise ValueError(f"Invalid pos_mode: {self.pos_mode}")
        if self.order_type not in {"market", "limit"}:
            raise ValueError(f"Invalid order_type: {self.order_type}")
        if self.sizing_mode not in {"risk_pct", "fixed_usdt"}:
            raise ValueError(f"Invalid sizing_mode: {self.sizing_mode}")
        if not 0.0 <= float(self.manual_sl_pct) <= 50.0:
            raise ValueError(f"manual_sl_pct must be in [0, 50], got {self.manual_sl_pct}")
        if not 0.0 <= float(self.manual_tp_pct) <= 200.0:
            raise ValueError(f"manual_tp_pct must be in [0, 200], got {self.manual_tp_pct}")
        if self.risk_pct <= 0 or self.risk_pct > 100:
            raise ValueError(f"risk_pct must be in (0, 100], got {self.risk_pct}")
        if self.fixed_margin_usdt <= 0:
            raise ValueError(f"fixed_margin_usdt must be > 0, got {self.fixed_margin_usdt}")
        if self.max_positions < 1:
            raise ValueError(f"max_positions must be >= 1, got {self.max_positions}")
        if self.top_volume_n < 0:
            raise ValueError(f"top_volume_n must be >= 0, got {self.top_volume_n}")
        if self.poll_interval_sec < 1:
            raise ValueError("poll_interval_sec must be >= 1")
        if self.selection_mode not in {"adaptive", "classic"}:
            raise ValueError(f"Invalid selection_mode: {self.selection_mode}")
        if self.trading_mode not in TRADING_MODE_IDS:
            raise ValueError(f"Invalid trading_mode: {self.trading_mode}")
        if not 0 <= int(self.adaptive_top_k) <= 10:
            raise ValueError("adaptive_top_k must be 0 (dynamic) or 1..10")

    def save(self, path: Path = DEFAULT_SETTINGS_PATH) -> None:
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path = DEFAULT_SETTINGS_PATH) -> TraderSettings:
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        valid_fields = cls.__dataclass_fields__.keys()
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        settings = cls(**filtered)
        settings.validate()
        return settings
