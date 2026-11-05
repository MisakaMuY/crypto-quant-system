"""Identify public data environments without granting production account access."""

import time

import ccxt

from exchange.okx import proxy_url

SOURCES = {
    "OKX_DEMO_PUBLIC_V1": {"exchange": "OKX", "environment": "DEMO", "volume_unit": "CONTRACTS"},
    "OKX_PRODUCTION_PUBLIC_V1": {
        "exchange": "OKX",
        "environment": "PRODUCTION_PUBLIC",
        "volume_unit": "CONTRACTS",
    },
}
READ_METHODS = frozenset(
    {
        "publicGetPublicTime",
        "publicGetPublicInstruments",
        "publicGetMarketHistoryCandles",
        "publicGetMarketBooks",
        "publicGetPublicMarkPrice",
        "publicGetPublicPositionTiers",
        "publicGetPublicFundingRate",
    }
)


class PublicReadClient:
    """Only named unauthenticated GETs; no order, credential or account interface."""

    def __init__(self, source_id: str, *, transport=None):
        if source_id not in SOURCES:
            raise ValueError("Unknown public market data source")
        self.source_id = source_id
        if transport is None:
            options = {
                "enableRateLimit": True,
                "timeout": 20_000,
                "verbose": False,
                "options": {"maxRetriesOnFailure": 0},
            }
            if proxy := proxy_url({}):
                options["httpsProxy"] = proxy
            transport = ccxt.okx(options)
            transport.set_sandbox_mode(source_id == "OKX_DEMO_PUBLIC_V1")
        self._transport = transport
        self._methods = {}
        self.verify()

    def verify(self):
        client = self._transport
        if (
            client.id != "okx"
            or client.verbose is not False
            or any(getattr(client, name, None) for name in ("apiKey", "secret", "password"))
        ):
            raise ValueError("Public market reader requires credential-free OKX transport")
        demo = self.source_id == "OKX_DEMO_PUBLIC_V1"
        if (
            bool(client.options.get("sandboxMode")) != demo
            or ((client.headers or {}).get("x-simulated-trading") == "1") != demo
        ):
            raise ValueError("Public market source transport mismatch")

    def __getattr__(self, name):
        if name in {"apiKey", "secret", "password"}:
            return None
        if name in {"id", "verbose", "options", "headers"}:
            return getattr(self._transport, name)
        if name not in READ_METHODS:
            raise AttributeError("Public market reader forbids this operation")
        if name in self._methods:
            return self._methods[name]

        def read(*args, **kwargs):
            self.verify()
            for attempt in range(3):
                try:
                    return getattr(self._transport, name)(*args, **kwargs)
                except (ccxt.NetworkError, ccxt.RateLimitExceeded):
                    if attempt == 2:
                        raise ValueError("Public market GET failed") from None
                    time.sleep(0.25 * (attempt + 1))

        self._methods[name] = read
        return read


def source_metadata(client) -> dict:
    if isinstance(client, PublicReadClient):
        client.verify()
        identity = client.source_id
    elif (
        client.id == "okx"
        and client.verbose is False
        and client.options.get("sandboxMode") is True
        and (client.headers or {}).get("x-simulated-trading") == "1"
    ):
        identity = "OKX_DEMO_PUBLIC_V1"
    else:
        raise ValueError("Market data environment is not verified")
    return {"id": identity, **SOURCES[identity]}
