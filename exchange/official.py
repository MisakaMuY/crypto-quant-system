"""Compatibility boundary backed by the pinned OKX official REST SDK, not ccxt HTTP."""

import json
import os
import queue
import shutil
import subprocess
import threading
import weakref
from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from hashlib import sha256
from pathlib import Path

import ccxt  # Error compatibility only; no ccxt client or HTTP is constructed here.

ENDPOINTS = {
    "publicGetPublicTime": "public/time",
    "publicGetPublicInstruments": "public/instruments",
    "publicGetPublicFundingRate": "public/funding-rate",
    "publicGetPublicMarkPrice": "public/mark-price",
    "publicGetPublicPositionTiers": "public/position-tiers",
    "publicGetMarketBooks": "market/books",
    "publicGetMarketHistoryCandles": "market/history-candles",
    "publicGetMarketHistoryMarkPriceCandles": "market/history-mark-price-candles",
    "publicGetPublicFundingRateHistory": "public/funding-rate-history",
    "publicGetPublicOpenInterest": "public/open-interest",
    "privateGetAccountConfig": "account/config",
    "privateGetAccountBalance": "account/balance",
    "privateGetAccountBills": "account/bills",
    "privateGetAccountPositions": "account/positions",
    "privateGetAccountPositionsHistory": "account/positions-history",
    "privateGetAccountTradeFee": "account/trade-fee",
    "privateGetAccountLeverageInfo": "account/leverage-info",
    "privateGetTradeOrder": "trade/order",
    "privateGetTradeOrderAlgo": "trade/order-algo",
    "privateGetTradeOrdersPending": "trade/orders-pending",
    "privateGetTradeOrdersAlgoPending": "trade/orders-algo-pending",
    "privateGetTradeFillsHistory": "trade/fills-history",
    "privateGetTradeFills": "trade/fills",
    "privatePostTradeCancelOrder": "trade/cancel-order",
    "privatePostTradeCancelAlgos": "trade/cancel-algos",
}
RUNTIME = Path(__file__).parent / "vendor/official_runtime.cjs"


class OfficialClient:
    id = "okx"
    transport_id = "OKX_AGENT_TRADE_KIT_1.5.1"
    enableRateLimit = True
    verbose = False
    timeout = 20_000

    def __init__(self, env, *, demo=True, allow_writes=False, request=None):
        self.options = {"sandboxMode": demo, "maxRetriesOnFailure": 0}
        self.headers = {"x-simulated-trading": "1"} if demo else {}
        self._env = dict(env)
        self.apiKey = env.get("OKX_API_KEY")
        self.secret = env.get("OKX_API_SECRET")
        self.password = env.get("OKX_API_PASSPHRASE")
        self.httpsProxy = env.get("OKX_PROXY")
        self._writes = allow_writes and demo
        self._request_override = request
        self._process = None
        self._lock = threading.Lock()
        self._sequence = 0
        self.markets = {}

    def __getattr__(self, name):
        if name not in ENDPOINTS:
            raise AttributeError(name)
        method = "POST" if name.startswith("privatePost") else "GET"
        owner = weakref.proxy(self)

        def call(params=None):
            return owner._request(method, ENDPOINTS[name], params or {})

        self.__dict__[name] = call
        return call

    def _start(self):
        node = shutil.which("node")
        if not node or not RUNTIME.is_file():
            raise ccxt.ExchangeError("OFFICIAL_RUNTIME_UNAVAILABLE")
        lock = json.loads(RUNTIME.with_name("SourceLock.json").read_bytes())
        if sha256(RUNTIME.read_bytes()).hexdigest() != lock["artifact_sha256"]:
            raise ccxt.ExchangeError("OFFICIAL_RUNTIME_HASH_MISMATCH")
        from exchange.okx import proxy_url

        child = os.environ.copy()
        child.update(
            CQS_DEMO="1" if self.options["sandboxMode"] else "0",
            CQS_WRITES="1" if self._writes else "0",
            CQS_KEY=self._env.get("OKX_API_KEY", ""),
            CQS_SECRET=self._env.get("OKX_API_SECRET", ""),
            CQS_PASSPHRASE=self._env.get("OKX_API_PASSPHRASE", ""),
            CQS_PROXY=proxy_url(self._env) or "",
            CQS_BASE_URL={
                "global": "https://www.okx.com",
                "eea": "https://eea.okx.com",
                "us": "https://us.okx.com",
                "tr": "https://tr.okx.com",
            }[self._env.get("OKX_SITE", "global")],
        )
        self._process = subprocess.Popen(
            [node, str(RUNTIME)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf8",
            env=child,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._responses = queue.Queue()
        stream, responses = self._process.stdout, self._responses

        def reader():
            try:
                for line in stream:
                    responses.put(line)
            except (OSError, ValueError):
                pass
            finally:
                responses.put(None)

        threading.Thread(target=reader, daemon=True).start()

    def _request(self, method, endpoint, params):
        if method == "POST" and not self._writes:
            raise ccxt.PermissionDenied("OFFICIAL_WRITE_DISABLED")
        if self._request_override:
            return self._request_override(method, endpoint, params, dict(self.headers))
        with self._lock:
            if self._process is None:
                self._start()
            self._sequence += 1
            request = {"id": self._sequence, "method": method, "endpoint": endpoint}
            request["body" if method == "POST" else "query"] = params
            if method == "POST" and self.headers.get("expTime"):
                request["expTime"] = self.headers["expTime"]
            try:
                self._process.stdin.write(json.dumps(request) + "\n")
                self._process.stdin.flush()
                line = self._responses.get(timeout=self.timeout / 1000 + 2)
                response = json.loads(line) if line else {}
                if response.get("id") != self._sequence:
                    raise ValueError("Response identity")
            except (OSError, ValueError, TypeError, queue.Empty):
                self.close()
                raise ccxt.RequestTimeout("OFFICIAL_RESPONSE_UNKNOWN_NO_WRITE_RETRY") from None
            if not response.get("ok"):
                code = response.get("code")
                kind = response.get("kind")
                error = (
                    ccxt.OrderNotFound
                    if code == "51603"
                    else ccxt.AuthenticationError
                    if kind == "AuthenticationError"
                    else ccxt.NetworkError
                    if kind == "NetworkError"
                    else ccxt.RateLimitExceeded
                    if kind == "RateLimitError"
                    else ccxt.ExchangeError
                )
                failure = error(
                    "OFFICIAL_" + (code if code and code.isdecimal() else "REQUEST_FAILED")
                )
                failure.exchange_code = code
                raise failure
            return response["response"]

    def close(self):
        process, self._process = self._process, None
        if process:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def set_sandbox_mode(self, enabled):
        if self._process is not None:
            raise ValueError("Cannot switch an active official session")
        self.options["sandboxMode"] = bool(enabled)
        self.headers = {"x-simulated-trading": "1"} if enabled else {}
        self._writes = self._writes and enabled

    def load_markets(self):
        if not self.markets:
            raw = self.publicGetPublicInstruments({"instType": "SWAP"})
            for row in raw["data"]:
                if row.get("settleCcy") != "USDT" or row.get("ctType") != "linear":
                    continue
                symbol = row["instId"].replace("-USDT-SWAP", "/USDT:USDT")
                self.markets[symbol] = {
                    "id": row["instId"],
                    "symbol": symbol,
                    "active": row["state"] == "live",
                    "swap": True,
                    "linear": True,
                    "contract": True,
                    "settle": "USDT",
                    "quote": "USDT",
                    "contractSize": str(Decimal(row["ctVal"]) * Decimal(row.get("ctMult", "1"))),
                    "info": row,
                }
        return self.markets

    def _precision(self, symbol, value, key, rounding):
        step = Decimal(self.load_markets()[symbol]["info"][key])
        if not step.is_finite() or step <= 0:
            raise ValueError("Invalid instrument step")
        return format((Decimal(str(value)) / step).to_integral_value(rounding=rounding) * step, "f")

    def amount_to_precision(self, symbol, value):
        return self._precision(symbol, value, "lotSz", ROUND_DOWN)

    def price_to_precision(self, symbol, value):
        return self._precision(symbol, value, "tickSz", ROUND_HALF_UP)

    def set_leverage(self, leverage, symbol, params):
        return self._request(
            "POST",
            "account/set-leverage",
            {
                "instId": self.load_markets()[symbol]["id"],
                "lever": str(leverage),
                "mgnMode": params.get("mgnMode", params.get("marginMode")),
                "posSide": params.get("posSide", "net"),
            },
        )

    def create_order(self, symbol, kind, side, amount, price, params):
        body = {
            "instId": self.load_markets()[symbol]["id"],
            "tdMode": params.get("marginMode"),
            "posSide": params.get("posSide"),
            "side": side,
            "sz": str(amount),
            "ordType": "fok" if params.get("timeInForce") == "FOK" else kind,
            "clOrdId": params["clientOrderId"],
            "reduceOnly": params.get("reduceOnly", False),
        }
        if price is not None:
            body["px"] = str(price)
        if "attachAlgoOrds" in params:
            body["attachAlgoOrds"] = params["attachAlgoOrds"]
        response = self._request("POST", "trade/order", body)
        rows = response.get("data", [])
        if len(rows) != 1 or rows[0].get("sCode") != "0":
            raise ccxt.ExchangeError("OFFICIAL_ORDER_RESPONSE_UNCONFIRMED")
        return {"id": rows[0]["ordId"], "clientOrderId": rows[0].get("clOrdId"), "symbol": symbol}

    @staticmethod
    def instrument(symbol):
        return symbol.replace("/USDT:USDT", "-USDT-SWAP")

    def fetch_time(self):
        return int(self.publicGetPublicTime()["data"][0]["ts"])

    @staticmethod
    def iso8601(timestamp):
        return (
            datetime.fromtimestamp(timestamp / 1000, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    def fetch_ticker(self, symbol):
        row = self._request("GET", "market/ticker", {"instId": self.instrument(symbol)})["data"][0]
        return {
            "symbol": symbol,
            "last": float(row["last"]),
            "bid": float(row["bidPx"]),
            "ask": float(row["askPx"]),
            "timestamp": int(row["ts"]),
        }

    def fetch_ohlcv(self, symbol, timeframe="15m", since=None, limit=48):
        query = {"instId": self.instrument(symbol), "bar": timeframe, "limit": str(limit)}
        if since is not None:
            query["before"] = str(since)
        rows = self._request("GET", "market/candles", query)["data"]
        return sorted([[int(r[0]), *[float(v) for v in r[1:6]]] for r in rows])

    def fetch_funding_rate(self, symbol):
        row = self.publicGetPublicFundingRate({"instId": self.instrument(symbol)})["data"][0]
        return {"symbol": symbol, "fundingRate": float(row["fundingRate"]), "info": row}

    def fetch_balance(self):
        row = self.privateGetAccountBalance({"ccy": "USDT"})["data"][0]
        usdt = next(d for d in row["details"] if d["ccy"] == "USDT")
        return {"USDT": {"total": usdt["eq"], "free": usdt["availBal"]}, "info": row}
