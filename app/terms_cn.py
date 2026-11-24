"""Central bilingual (English + Chinese) formatters for UI enum codes, statuses, and timestamps."""

from __future__ import annotations

from datetime import datetime

SPLIT_LABELS: dict[str, str] = {
    "TRAIN": "TRAIN (训练研究期)",
    "VALIDATION": "VALIDATION (独立验证期)",
    "REGRESSION": "REGRESSION (回归重测期)",
    "FORWARD_RESEARCH": "FORWARD_RESEARCH (前瞻观察期)",
}

EXIT_REASON_LABELS: dict[str, str] = {
    "STOP_LOSS_FILLED": "STOP_LOSS_FILLED (止损触发平仓)",
    "TAKE_PROFIT_FILLED": "TAKE_PROFIT_FILLED (止盈触发平仓)",
    "MANUAL_CLOSE": "MANUAL_CLOSE (手动市价平仓)",
    "EXIT_HOLD_TIMEOUT": "EXIT_HOLD_TIMEOUT (持仓超时平仓)",
    "HOLD_TIMEOUT": "HOLD_TIMEOUT (持仓超时平仓)",
    "EXIT_STAGNATION": "EXIT_STAGNATION (行情停滞平仓)",
    "STAGNATION_EXIT": "STAGNATION_EXIT (行情停滞平仓)",
    "LIQUIDATED": "LIQUIDATED (触发强平)",
    "EXIT_SIGNAL": "EXIT_SIGNAL (策略信号平仓)",
    "EXIT_REVERSE_SIGNAL": "EXIT_REVERSE_SIGNAL (反向信号平仓)",
    "EXIT_ADAPTIVE_FLIP": "EXIT_ADAPTIVE_FLIP (动态择策转向平仓)",
    "ADAPTIVE_FLIP": "ADAPTIVE_FLIP (动态择策转向)",
    "EXIT_BREAKEVEN_LOCK": "EXIT_BREAKEVEN_LOCK (移动保本锁利平仓)",
    "BREAKEVEN_LOCK": "BREAKEVEN_LOCK (移动保本锁利)",
    "EXIT_TRAILING_TP": "EXIT_TRAILING_TP (自适应追踪止盈平仓)",
    "TRAILING_TP": "TRAILING_TP (追踪止盈平仓)",
    "STOP_LOSS": "STOP_LOSS (止损平仓)",
    "TAKE_PROFIT": "TAKE_PROFIT (止盈平仓)",
    "TRAILING_STOP": "TRAILING_STOP (移动止损平仓)",
    "BREAKEVEN_STOP": "BREAKEVEN_STOP (保本止损平仓)",
    "TIME_EXPIRY": "TIME_EXPIRY (到期自动平仓)",
    "TIMEOUT": "TIMEOUT (超时平仓)",
    "WINDOW_END": "WINDOW_END (回测窗口结束平仓)",
    "NO_TRADE": "NO_TRADE (未入场观望)",
    "EXTERNAL_OR_EXCHANGE_CLOSE": "EXTERNAL_OR_EXCHANGE_CLOSE (交易所端/外部平仓)",
    "CLOSED_WHILE_OFFLINE": "CLOSED_WHILE_OFFLINE (离线期间已平仓)",
    "ENTRY_CANCELED": "ENTRY_CANCELED (入场委托已撤单)",
    "ENTRY_EXPIRED": "ENTRY_EXPIRED (入场委托超时撤单)",
    "PIPELINE_TEST_OK": "PIPELINE_TEST_OK (全链路自测平仓)",
    "OPEN_FLOATING_LOSS": "OPEN_FLOATING_LOSS (当前持仓浮亏)",
    "LOSS": "LOSS (亏损离场)",
}

_EXIT_CN_BY_CODE: dict[str, str] = {
    k: v.split("(", 1)[1].rstrip(")") for k, v in EXIT_REASON_LABELS.items() if "(" in v
}

SIDE_LABELS: dict[str, str] = {
    "LONG": "LONG (做多)",
    "SHORT": "SHORT (做空)",
    "NO_TRADE": "NO_TRADE (观望)",
    "HOLD": "HOLD (持仓观望)",
    "SKIP": "SKIP (跳过)",
    "buy": "buy (买入)",
    "BUY": "BUY (买入)",
    "sell": "sell (卖出)",
    "SELL": "SELL (卖出)",
    "net": "net (单向净仓)",
}

REGIME_LABELS: dict[str, str] = {
    "TREND": "TREND (趋势行情)",
    "RANGE": "RANGE (震荡区间)",
    "SQUEEZE": "SQUEEZE (缩量蓄势)",
    "TRANSITION": "TRANSITION (转换过渡)",
    "CROWDED_FUNDING": "CROWDED_FUNDING (拥挤费率)",
}

MGN_MODE_LABELS: dict[str, str] = {
    "cross": "cross (全仓)",
    "isolated": "isolated (逐仓)",
}

POS_MODE_LABELS: dict[str, str] = {
    "net_mode": "net_mode (单向持仓)",
    "long_short_mode": "long_short_mode (双向持仓)",
}

ORD_TYPE_LABELS: dict[str, str] = {
    "market": "market (市价)",
    "limit": "limit (限价)",
    "post_only": "post_only (只做Maker)",
    "fok": "fok (全部成交或撤销)",
    "ioc": "ioc (立即成交否则取消)",
    "conditional": "conditional (单向止盈止损)",
    "oco": "oco (双向止盈止损)",
    "move_order_stop": "move_order_stop (移动止盈止损)",
    "trigger": "trigger (计划委托)",
}

ORD_STATE_LABELS: dict[str, str] = {
    "live": "live (挂单中)",
    "effective": "effective (已生效)",
    "partially_filled": "partially_filled (部分成交)",
    "filled": "filled (已成交)",
    "canceled": "canceled (已撤单)",
    "order_failed": "order_failed (委托失败)",
}

UPGRADE_MODULE_LABELS: dict[str, str] = {
    "MATCHED": "MATCHED (表现吻合)",
    "DYNAMIC_SELECTOR": "DYNAMIC_SELECTOR (动态择策层)",
    "STRATEGY_LOGIC": "STRATEGY_LOGIC (策略内容层)",
    "EXIT_AND_TRAIL": "EXIT_AND_TRAIL (止盈保本追踪层)",
    "SELECTOR_THRESHOLD": "SELECTOR_THRESHOLD (择策门槛层)",
}

MODE_LABELS: dict[str, str] = {
    "DEMO": "DEMO (模拟盘)",
    "demo": "DEMO (模拟盘)",
    "LIVE": "LIVE (实盘)",
    "live": "LIVE (实盘)",
}

CHAN_TERM_LABELS: dict[str, str] = {
    "ABOVE": "ABOVE (中枢上方)",
    "BELOW": "BELOW (中枢下方)",
    "INSIDE": "INSIDE (中枢区间内)",
    "BULL_DIV": "BULL_DIV (底背驰·看多)",
    "BEAR_DIV": "BEAR_DIV (顶背驰·看空)",
    "1B": "1B (一买)",
    "2B": "2B (二买)",
    "3B": "3B (三买)",
    "1S": "1S (一卖)",
    "2S": "2S (二卖)",
    "3S": "3S (三卖)",
    "NONE": "NONE (无)",
}


def fmt_split(code: str) -> str:
    raw = str(code or "").strip()
    key = raw_split(raw)
    return SPLIT_LABELS.get(key, raw)


def raw_split(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    return s.split()[0].split("(")[0].strip()


def fmt_exit_reason(reason: str) -> str:
    s = str(reason or "").strip()
    if not s:
        return "—"
    if s in EXIT_REASON_LABELS:
        return EXIT_REASON_LABELS[s]
    upper = s.upper()
    if upper in EXIT_REASON_LABELS:
        return EXIT_REASON_LABELS[upper]

    for code, cn in sorted(_EXIT_CN_BY_CODE.items(), key=lambda kv: -len(kv[0])):
        if upper.startswith(code):
            if cn in s:
                return s
            rest = s[len(code) :].strip()
            if rest.startswith(":"):
                rest = rest[1:].strip()
            if rest.startswith("(") and rest.endswith(")"):
                rest = rest[1:-1].strip()
            return f"{code} ({cn} · {rest})" if rest else f"{code} ({cn})"
    return s


def fmt_side(side: str) -> str:
    s = str(side or "").strip()
    if not s:
        return ""
    return SIDE_LABELS.get(s, SIDE_LABELS.get(s.upper(), s))


def fmt_regime(regime: str) -> str:
    s = str(regime or "").strip()
    if not s:
        return "—"
    return REGIME_LABELS.get(s.upper(), s)


def fmt_mgn_mode(mgn: str) -> str:
    s = str(mgn or "").strip()
    if not s:
        return ""
    return MGN_MODE_LABELS.get(s.lower(), s)


def fmt_pos_mode(pm: str) -> str:
    s = str(pm or "").strip()
    if not s:
        return "—"
    return POS_MODE_LABELS.get(s, s)


def fmt_ord_type(ot: str) -> str:
    s = str(ot or "").strip()
    if not s:
        return ""
    return ORD_TYPE_LABELS.get(s.lower(), s)


def fmt_ord_state(st: str) -> str:
    s = str(st or "").strip()
    if not s:
        return ""
    return ORD_STATE_LABELS.get(s.lower(), s)


def fmt_upgrade_module(mod: str) -> str:
    s = str(mod or "").strip()
    if not s:
        return ""
    return UPGRADE_MODULE_LABELS.get(s.upper(), s)


def fmt_mode(mode: str) -> str:
    s = str(mode or "").strip()
    if not s:
        return ""
    return MODE_LABELS.get(s, s)


def fmt_chan_term(term: str) -> str:
    s = str(term or "").strip()
    if not s:
        return "NONE (无)"
    return CHAN_TERM_LABELS.get(s, s)


def fmt_trade_time(opened_ms: int | None, closed_ms: int | None, *, short: bool = False) -> str:
    ts = closed_ms if (closed_ms is not None and closed_ms > 0) else opened_ms
    if not ts or ts <= 0:
        return "—"
    dt = datetime.fromtimestamp(ts / 1000.0)
    return dt.strftime("%m-%d %H:%M:%S" if short else "%Y-%m-%d %H:%M:%S")
