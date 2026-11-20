"""Stable failure categories only: no exception messages, headers or API bodies."""

import ccxt

DOMAIN_CODES = {
    "INSTRUMENT_NOT_ELIGIBLE",
    "INSTRUMENT_ID_UNKNOWN",
    "ORDER_FILL_INVALID",
    "ORDER_IDENTITY_MISMATCH",
    "ACCOUNT_MODE_NOT_SUPPORTED",
    "DEMO_TRANSPORT_NOT_VERIFIED",
    "API_PERMISSIONS_UNSAFE_OR_UNKNOWN",
    "ACCOUNT_ID_CHANGED",
    "ACCOUNT_ID_UNKNOWN",
    "ACCOUNT_CONFIGURATION_UNKNOWN",
    "ORDER_NOT_IN_ACCOUNT_JOURNAL",
    "ORDER_NOT_FOUND_IS_NOT_A_REJECTION",
    "ORDER_STATUS_UNKNOWN",
    "EXCHANGE_RESPONSE_UNKNOWN",
    "MISSING_EXCHANGE_NUMBER",
    "INVALID_EXCHANGE_NUMBER",
    "EXCHANGE_READ_UNKNOWN",
}


def failure_category(error):
    code = getattr(error, "exchange_code", None)
    if isinstance(code, str) and code.isascii() and code.isdecimal() and 3 <= len(code) <= 6:
        return "OKX_CODE_" + code
    if str(error) in DOMAIN_CODES:
        return str(error)
    for kind, label in (
        (ccxt.OrderNotFound, "ORDER_NOT_FOUND_UNCONFIRMED"),
        (ccxt.InvalidNonce, "CLOCK_OR_NONCE_ERROR"),
        (ccxt.AuthenticationError, "AUTHENTICATION_FAILED"),
        (ccxt.PermissionDenied, "PERMISSION_DENIED"),
        (ccxt.RateLimitExceeded, "RATE_LIMITED"),
        (ccxt.RequestTimeout, "READ_TIMEOUT"),
        (ccxt.NetworkError, "NETWORK_FAILURE"),
        (ccxt.InvalidOrder, "ORDER_REQUEST_INVALID"),
        (ccxt.ExchangeError, "EXCHANGE_RESPONSE_ERROR"),
    ):
        if isinstance(error, kind):
            return label
    return "LOCAL_PROTOCOL_FAILURE"
