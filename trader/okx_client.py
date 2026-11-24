"""Clean OKX v5 USDT-SWAP client built on ccxt.okx (demo & live, isolated & cross)."""

from __future__ import annotations

import os
import time
import urllib.request
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import ccxt

from trader.config import REPO_ROOT
from trader.risk import InstrumentSpec
from validation_core.contracts import Bar

DEFAULT_ENV_PATH = REPO_ROOT / ".env"

TIMEFRAME_TO_BAR = {
    "1s": ("1s", 1_000),
    "1m": ("1m", 60_000),
    "5m": ("5m", 300_000),
    "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000),
    "1h": ("1H", 3_600_000),
    "4h": ("4H", 14_400_000),
    "1d": ("1D", 86_400_000),
}


def load_env(path: Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip("'\"")
    return values


def resolve_proxy(env: dict[str, str]) -> str | None:
    return (
        env.get("OKX_PROXY")
        or os.environ.get("OKX_PROXY")
        or urllib.request.getproxies().get("https")
        or urllib.request.getproxies().get("http")
    )


def _okx_error_message(exc: Exception) -> str:
    msg = str(exc)
    # Never leak API keys/secrets if somehow present
    if len(msg) > 300:
        msg = msg[:300] + "..."
    return f"{type(exc).__name__}: {msg}"


@dataclass(frozen=True)
class AccountSummary:
    mode: str
    connected: bool
    server_time_ms: int
    acct_lv: str
    pos_mode: str  # "net_mode" | "long_short_mode"
    perms: tuple[str, ...]
    usdt_equity: Decimal
    usdt_avail: Decimal
    total_equity_usd: Decimal
    error: str = ""


class OkxClient:
    """Thread-safe thin wrapper around ccxt.okx v5 endpoints."""

    def __init__(self, *, mode: str = "demo", env_path: Path = DEFAULT_ENV_PATH) -> None:
        if mode not in {"demo", "live"}:
            raise ValueError(f"Unsupported mode: {mode}")
        self.mode = mode
        self.env_path = env_path
        self._env = load_env(env_path)
        self._specs: dict[str, InstrumentSpec] = {}
        self._categories: dict[str, str] = {}
        self._pos_mode: str = "net_mode"
        self.client = self._build_ccxt()

    def _credentials(self) -> tuple[str, str, str]:
        if self.mode == "live" and self._env.get("OKX_LIVE_API_KEY"):
            return (
                self._env.get("OKX_LIVE_API_KEY", ""),
                self._env.get("OKX_LIVE_API_SECRET", ""),
                self._env.get("OKX_LIVE_API_PASSPHRASE", ""),
            )
        return (
            self._env.get("OKX_API_KEY", ""),
            self._env.get("OKX_API_SECRET", ""),
            self._env.get("OKX_API_PASSPHRASE", ""),
        )

    def has_credentials(self) -> bool:
        return all(self._credentials())

    def _build_ccxt(self) -> ccxt.okx:
        options: dict[str, Any] = {
            "enableRateLimit": True,
            "timeout": 20_000,
            "options": {"defaultType": "swap"},
        }
        proxy = resolve_proxy(self._env)
        if proxy:
            options["httpsProxy"] = proxy
        key, secret, passphrase = self._credentials()
        if key and secret and passphrase:
            options["apiKey"] = key
            options["secret"] = secret
            options["password"] = passphrase
        ex = ccxt.okx(options)
        if self.mode == "demo":
            ex.set_sandbox_mode(True)
        return ex

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:  # noqa: BLE001
            pass

    def _retry_read(self, fn, *args, **kwargs):
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                return fn(*args, **kwargs)
            except (ccxt.NetworkError, ccxt.RateLimitExceeded, ccxt.RequestTimeout) as exc:
                last_err = exc
                time.sleep(0.4 * (attempt + 1))
        raise last_err  # type: ignore[misc]

    # ---------- Account & Connectivity ----------

    def test_connection(self) -> AccountSummary:
        try:
            ts_resp = self._retry_read(self.client.publicGetPublicTime)
            server_ms = int(ts_resp["data"][0]["ts"])
        except Exception as exc:  # noqa: BLE001
            return AccountSummary(
                self.mode,
                False,
                0,
                "",
                "net_mode",
                (),
                Decimal("0"),
                Decimal("0"),
                Decimal("0"),
                error=f"无法连接欧易公开接口: {_okx_error_message(exc)}",
            )

        if not self.has_credentials():
            return AccountSummary(
                self.mode,
                False,
                server_ms,
                "",
                "net_mode",
                (),
                Decimal("0"),
                Decimal("0"),
                Decimal("0"),
                error=f"未在 {self.env_path} 配置 API Key",
            )

        try:
            cfg = self._retry_read(self.client.privateGetAccountConfig)["data"][0]
            pos_mode = str(cfg.get("posMode", "net_mode"))
            self._pos_mode = pos_mode
            acct_lv = str(cfg.get("acctLv", ""))
            perms = tuple(sorted(p.strip() for p in str(cfg.get("perm", "")).split(",") if p.strip()))
            bal_row = self._retry_read(self.client.privateGetAccountBalance, {"ccy": "USDT"})["data"][0]
            total_eq = Decimal(str(bal_row.get("totalEq") or "0"))
            usdt_detail = next((d for d in bal_row.get("details", []) if d.get("ccy") == "USDT"), {})
            usdt_eq = Decimal(str(usdt_detail.get("eq") or "0"))
            usdt_avail = Decimal(str(usdt_detail.get("availBal") or "0"))
            return AccountSummary(
                mode=self.mode,
                connected=True,
                server_time_ms=server_ms,
                acct_lv=acct_lv,
                pos_mode=pos_mode,
                perms=perms,
                usdt_equity=usdt_eq,
                usdt_avail=usdt_avail,
                total_equity_usd=total_eq,
            )
        except Exception as exc:  # noqa: BLE001
            return AccountSummary(
                self.mode,
                False,
                server_ms,
                "",
                "net_mode",
                (),
                Decimal("0"),
                Decimal("0"),
                Decimal("0"),
                error=f"私有接口验证失败: {_okx_error_message(exc)}",
            )

    @property
    def pos_mode(self) -> str:
        return self._pos_mode

    def resolve_pos_side(self, side: str, user_pos_mode: str = "auto") -> str:
        """Map LONG/SHORT to OKX posSide based on account posMode."""
        effective = self._pos_mode if user_pos_mode == "auto" else user_pos_mode
        if effective in {"long_short", "long_short_mode"}:
            return "long" if side.upper() == "LONG" else "short"
        return "net"

    # ---------- Market Data & Instruments ----------

    def load_instruments(self, force: bool = False) -> dict[str, InstrumentSpec]:
        if self._specs and not force:
            return self._specs
        resp = self._retry_read(self.client.publicGetPublicInstruments, {"instType": "SWAP"})
        specs: dict[str, InstrumentSpec] = {}
        categories: dict[str, str] = {}
        for row in resp.get("data", []):
            if row.get("state") != "live" or row.get("settleCcy") != "USDT" or row.get("ctType") != "linear":
                continue
            inst_id = row["instId"]
            categories[inst_id] = str(row.get("instCategory") or "1")
            specs[inst_id] = InstrumentSpec(
                inst_id=inst_id,
                ct_val=Decimal(str(row["ctVal"])),
                ct_mult=Decimal(str(row.get("ctMult") or "1")),
                lot_sz=Decimal(str(row["lotSz"])),
                min_sz=Decimal(str(row["minSz"])),
                tick_sz=Decimal(str(row["tickSz"])),
            )
        self._specs = specs
        self._categories = categories
        return specs

    def get_spec(self, inst_id: str) -> InstrumentSpec:
        specs = self.load_instruments()
        if inst_id not in specs:
            specs = self.load_instruments(force=True)
        if inst_id not in specs:
            raise ValueError(f"Unknown or inactive OKX SWAP instrument: {inst_id}")
        return specs[inst_id]

    def fetch_top_volume_swaps(
        self,
        top_n: int = 10,
        fixed_symbols: list[str] | None = None,
        *,
        crypto_only: bool = True,
    ) -> list[str]:
        specs = self.load_instruments()
        result: list[str] = []
        for s in fixed_symbols or []:
            s_clean = s.strip().upper()
            if s_clean in specs and s_clean not in result:
                result.append(s_clean)
        if top_n <= 0:
            return result
        resp = self._retry_read(self.client.publicGetMarketTickers, {"instType": "SWAP"})
        scored: list[tuple[Decimal, str]] = []
        for row in resp.get("data", []):
            inst_id = row.get("instId", "")
            if inst_id not in specs:
                continue
            # OKX instCategory: "1" = Crypto, "3" = Stocks, "4" = Commodities
            if crypto_only and self._categories.get(inst_id, "1") != "1":
                continue
            try:
                last = Decimal(str(row.get("last") or "0"))
                vol_ccy = Decimal(str(row.get("volCcy24h") or "0"))
                usdt_vol = vol_ccy * last
                scored.append((usdt_vol, inst_id))
            except Exception:  # noqa: BLE001
                continue
        scored.sort(key=lambda x: x[0], reverse=True)
        for _, inst_id in scored:
            if len(result) >= len(fixed_symbols or []) + top_n:
                break
            if inst_id not in result:
                result.append(inst_id)
        return result

    def fetch_price_limit(self, inst_id: str) -> tuple[Decimal, Decimal]:
        """Return (buyLmt, sellLmt) for an instrument."""
        row = self._retry_read(self.client.publicGetPublicPriceLimit, {"instId": inst_id})["data"][0]
        return Decimal(str(row["buyLmt"])), Decimal(str(row["sellLmt"]))

    def fetch_ticker(self, inst_id: str) -> dict[str, Any]:
        row = self._retry_read(self.client.publicGetMarketTicker, {"instId": inst_id})["data"][0]
        last = Decimal(str(row["last"]))
        open24 = Decimal(str(row.get("open24h") or last))
        pct = ((last - open24) / open24 * Decimal("100")) if open24 > 0 else Decimal("0")
        return {
            "instId": inst_id,
            "last": last,
            "bid": Decimal(str(row.get("bidPx") or last)),
            "ask": Decimal(str(row.get("askPx") or last)),
            "high24h": Decimal(str(row.get("high24h") or last)),
            "low24h": Decimal(str(row.get("low24h") or last)),
            "volCcy24h": Decimal(str(row.get("volCcy24h") or "0")),
            "change_pct": pct,
            "ts": int(row["ts"]),
        }

    def fetch_mark_price(self, inst_id: str) -> Decimal:
        row = self._retry_read(self.client.publicGetPublicMarkPrice, {"instType": "SWAP", "instId": inst_id})["data"][0]
        return Decimal(str(row["markPx"]))

    def fetch_funding_rate(self, inst_id: str) -> Decimal:
        row = self._retry_read(self.client.publicGetPublicFundingRate, {"instId": inst_id})["data"][0]
        return Decimal(str(row.get("fundingRate") or "0"))

    def fetch_closed_bars(self, inst_id: str, timeframe: str = "5m", limit: int = 200) -> tuple[Bar, ...]:
        """Fetch confirmed closed OHLCV bars as validation_core Bar objects."""
        bar_str, step_ms = TIMEFRAME_TO_BAR[timeframe]
        by_start: dict[int, Bar] = {}
        after: str | None = None
        remaining_pages = max(1, (limit // 100) + 3)

        for page in range(remaining_pages):
            if page > 0 and bar_str == "1s":
                break
            params: dict[str, str] = {"instId": inst_id, "bar": bar_str, "limit": "300"}
            if after is not None:
                params["after"] = after
            endpoint = self.client.publicGetMarketCandles if page == 0 else self.client.publicGetMarketHistoryCandles
            try:
                rows = self._retry_read(endpoint, params).get("data", [])
            except ccxt.ExchangeError:
                if page > 0:
                    break
                raise
            if not rows:
                break
            oldest_ts: int | None = None
            for row in rows:
                # OKX candle: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
                ts = int(row[0])
                oldest_ts = ts if oldest_ts is None else min(oldest_ts, ts)
                confirm = str(row[8]) if len(row) > 8 else "1"
                if confirm != "1":
                    continue
                end_ms = ts + step_ms
                # Use quote volume (volCcyQuote) or base volume (volCcy) — volCcy is coin volume
                vol = Decimal(str(row[6] if len(row) > 6 and row[6] else row[5]))
                try:
                    by_start[ts] = Bar(
                        start_ms=ts,
                        end_ms=end_ms,
                        open=Decimal(str(row[1])),
                        high=Decimal(str(row[2])),
                        low=Decimal(str(row[3])),
                        close=Decimal(str(row[4])),
                        volume=vol,
                        available_at_ms=end_ms,
                    )
                except ValueError:
                    continue
            if len(by_start) >= limit or oldest_ts is None:
                break
            after = str(oldest_ts)

        ordered = [by_start[k] for k in sorted(by_start.keys())]
        return tuple(ordered[-limit:])

    def fetch_live_bars(self, inst_id: str, timeframe: str = "5m", limit: int = 200) -> tuple[Bar, ...]:
        """Fetch OHLCV bars including the current live unconfirmed forming candle for charting."""
        bar_str, step_ms = TIMEFRAME_TO_BAR[timeframe]
        by_start: dict[int, Bar] = {}
        after: str | None = None
        remaining_pages = max(1, (limit // 100) + 3)

        for page in range(remaining_pages):
            if page > 0 and bar_str == "1s":
                break
            params: dict[str, str] = {"instId": inst_id, "bar": bar_str, "limit": "300"}
            if after is not None:
                params["after"] = after
            endpoint = self.client.publicGetMarketCandles if page == 0 else self.client.publicGetMarketHistoryCandles
            try:
                rows = self._retry_read(endpoint, params).get("data", [])
            except ccxt.ExchangeError:
                if page > 0:
                    break
                raise
            if not rows:
                break
            oldest_ts: int | None = None
            for row in rows:
                ts = int(row[0])
                oldest_ts = ts if oldest_ts is None else min(oldest_ts, ts)
                confirm = str(row[8]) if len(row) > 8 else "1"
                end_ms = ts + step_ms
                vol = Decimal(str(row[6] if len(row) > 6 and row[6] else row[5]))
                try:
                    by_start[ts] = Bar(
                        start_ms=ts,
                        end_ms=end_ms,
                        open=Decimal(str(row[1])),
                        high=Decimal(str(row[2])),
                        low=Decimal(str(row[3])),
                        close=Decimal(str(row[4])),
                        volume=vol,
                        available_at_ms=end_ms if confirm == "1" else None,
                    )
                except ValueError:
                    continue
            if len(by_start) >= limit or oldest_ts is None:
                break
            after = str(oldest_ts)

        ordered = [by_start[k] for k in sorted(by_start.keys())]
        return tuple(ordered[-limit:])

    # ---------- Positions, Orders, Fills ----------

    def fetch_balance(self) -> tuple[Decimal, Decimal]:
        """Return (usdt_equity, usdt_available)."""
        bal_row = self._retry_read(self.client.privateGetAccountBalance, {"ccy": "USDT"})["data"][0]
        usdt = next((d for d in bal_row.get("details", []) if d.get("ccy") == "USDT"), {})
        return Decimal(str(usdt.get("eq") or "0")), Decimal(str(usdt.get("availBal") or "0"))

    def fetch_positions(self, inst_id: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, str] = {"instType": "SWAP"}
        if inst_id:
            params["instId"] = inst_id
        rows = self._retry_read(self.client.privateGetAccountPositions, params).get("data", [])
        active = []
        for r in rows:
            pos = Decimal(str(r.get("pos") or "0"))
            if pos == 0:
                continue
            raw_pos_side = str(r.get("posSide") or "net")
            side = "LONG" if (raw_pos_side == "long" or (raw_pos_side == "net" and pos > 0)) else "SHORT"
            avg_px = Decimal(str(r.get("avgPx") or "0"))
            mark_px = Decimal(str(r.get("markPx") or "0"))
            spec = self._specs.get(r["instId"])
            if spec is not None:
                ct_val_mult = spec.ct_val * spec.ct_mult
            else:
                notional = Decimal(str(r.get("notionalUsd") or "0"))
                ct_val_mult = (
                    notional / (abs(pos) * mark_px)
                    if (notional > 0 and mark_px > 0 and abs(pos) > 0)
                    else Decimal("0")
                )
            active.append(
                {
                    "instId": r["instId"],
                    "side": side,
                    "posSide": raw_pos_side,
                    "mgnMode": r.get("mgnMode", "isolated"),
                    "qty": abs(pos),
                    "avgPx": avg_px,
                    "markPx": mark_px,
                    "liqPx": Decimal(str(r.get("liqPx") or "0")) if r.get("liqPx") else Decimal("0"),
                    "upl": Decimal(str(r.get("upl") or "0")),
                    "uplRatio": Decimal(str(r.get("uplRatio") or "0")),
                    "lever": str(r.get("lever") or ""),
                    "margin": Decimal(str(r.get("margin") or r.get("imr") or "0")),
                    "ctValMult": ct_val_mult,
                    "cTime": int(r.get("cTime") or 0),
                }
            )
        return active

    def fetch_open_orders(self, inst_id: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, str] = {"instType": "SWAP"}
        if inst_id:
            params["instId"] = inst_id
        return self._retry_read(self.client.privateGetTradeOrdersPending, params).get("data", [])

    def fetch_algo_orders(self, inst_id: str | None = None) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for ord_type in ("conditional", "oco"):
            params: dict[str, str] = {"instType": "SWAP", "ordType": ord_type}
            if inst_id:
                params["instId"] = inst_id
            try:
                rows = self._retry_read(self.client.privateGetTradeOrdersAlgoPending, params).get("data", [])
                result.extend(rows)
            except Exception:  # noqa: BLE001
                continue
        return result

    def fetch_order(self, inst_id: str, ord_id: str) -> dict[str, Any] | None:
        try:
            rows = self._retry_read(self.client.privateGetTradeOrder, {"instId": inst_id, "ordId": ord_id}).get(
                "data", []
            )
            return rows[0] if rows else None
        except Exception:  # noqa: BLE001
            return None

    def fetch_recent_fills(self, inst_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        params: dict[str, str] = {"instType": "SWAP", "limit": str(limit)}
        if inst_id:
            params["instId"] = inst_id
        return self._retry_read(self.client.privateGetTradeFills, params).get("data", [])

    # ---------- Execution (Writes) ----------

    def set_leverage(
        self,
        inst_id: str,
        leverage: int,
        margin_mode: str = "isolated",
        pos_side: str = "net",
    ) -> None:
        body: dict[str, str] = {
            "instId": inst_id,
            "lever": str(int(leverage)),
            "mgnMode": margin_mode,
        }
        # OKX requires posSide ONLY when margin_mode == "isolated" AND pos_side in {"long", "short"}
        if margin_mode == "isolated" and pos_side in {"long", "short"}:
            body["posSide"] = pos_side
        resp = self.client.privatePostAccountSetLeverage(body)
        if resp.get("code") not in (None, "0"):
            raise RuntimeError(f"设置杠杆失败: code={resp.get('code')} msg={resp.get('msg')}")

    def place_order(
        self,
        *,
        inst_id: str,
        side: str,  # "LONG" | "SHORT"
        qty: Decimal,
        order_type: str = "market",  # "market" | "limit"
        price: Decimal | None = None,
        margin_mode: str = "isolated",
        pos_mode: str = "auto",
        reduce_only: bool = False,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """Place an OKX SWAP order with optional attached exchange-side SL/TP."""
        spec = self.get_spec(inst_id)
        qty_rounded = spec.round_qty(qty)
        if qty_rounded < spec.min_sz:
            raise ValueError(f"{inst_id} 下单张数 {qty_rounded} 小于最小张数 {spec.min_sz}")

        pos_side = self.resolve_pos_side(side, pos_mode)
        okx_side = "buy" if side.upper() == "LONG" else "sell"
        if reduce_only:
            # Closing a LONG means selling; closing a SHORT means buying
            okx_side = "sell" if side.upper() == "LONG" else "buy"

        cl_id = client_order_id or f"qt{uuid.uuid4().hex[:24]}"
        body: dict[str, Any] = {
            "instId": inst_id,
            "tdMode": margin_mode,
            "side": okx_side,
            "ordType": order_type,
            "sz": format(qty_rounded, "f"),
            "clOrdId": cl_id,
        }
        if pos_side in {"long", "short"}:
            body["posSide"] = pos_side
        if reduce_only and pos_side == "net":
            body["reduceOnly"] = True
        if order_type == "limit":
            if price is None:
                raise ValueError("限价单必须指定价格")
            body["px"] = format(spec.round_price(price), "f")

        if not reduce_only and (stop_loss is not None or take_profit is not None):
            attach: dict[str, str] = {"attachAlgoClOrdId": f"sl{uuid.uuid4().hex[:24]}"}
            if stop_loss is not None:
                attach["slTriggerPx"] = format(spec.round_price(stop_loss), "f")
                attach["slOrdPx"] = "-1"
                attach["slTriggerPxType"] = "mark"
            if take_profit is not None:
                attach["tpTriggerPx"] = format(spec.round_price(take_profit), "f")
                attach["tpOrdPx"] = "-1"
                attach["tpTriggerPxType"] = "mark"
            body["attachAlgoOrds"] = [attach]

        resp = self.client.privatePostTradeOrder(body)
        rows = resp.get("data", [])
        if not rows or rows[0].get("sCode") != "0":
            s_code = rows[0].get("sCode") if rows else resp.get("code")
            s_msg = rows[0].get("sMsg") if rows else resp.get("msg")
            raise RuntimeError(f"OKX 下单被拒 ({inst_id}): sCode={s_code} {s_msg}")
        row = rows[0]
        return {
            "ordId": row["ordId"],
            "clOrdId": row.get("clOrdId", cl_id),
            "instId": inst_id,
            "side": side.upper(),
            "posSide": pos_side,
            "qty": qty_rounded,
            "order_type": order_type,
            "price": price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
        }

    def close_position(
        self,
        *,
        inst_id: str,
        pos_side: str = "net",
        margin_mode: str = "isolated",
    ) -> dict[str, Any]:
        """Market-close an entire open position using OKX's native close-position endpoint."""
        body: dict[str, Any] = {
            "instId": inst_id,
            "mgnMode": margin_mode,
            "autoCxl": True,  # automatically cancel pending SL/TP/close orders on this position
        }
        if pos_side in {"long", "short"}:
            body["posSide"] = pos_side
        resp = self.client.privatePostTradeClosePosition(body)
        rows = resp.get("data", [])
        if resp.get("code") not in (None, "0") or not rows:
            raise RuntimeError(f"OKX 平仓失败 ({inst_id}): code={resp.get('code')} msg={resp.get('msg')}")
        return rows[0]

    def cancel_order(self, inst_id: str, ord_id: str) -> None:
        resp = self.client.privatePostTradeCancelOrder({"instId": inst_id, "ordId": ord_id})
        rows = resp.get("data", [])
        if rows and rows[0].get("sCode") not in ("0", "51400", "51401"):
            raise RuntimeError(f"撤单失败: {rows[0].get('sCode')} {rows[0].get('sMsg')}")

    def cancel_algo_order(self, inst_id: str, algo_id: str) -> None:
        resp = self.client.privatePostTradeCancelAlgos([{"instId": inst_id, "algoId": algo_id}])
        rows = resp.get("data", [])
        if rows and rows[0].get("sCode") not in ("0", "51400", "51401"):
            raise RuntimeError(f"撤条件单失败: {rows[0].get('sCode')} {rows[0].get('sMsg')}")
