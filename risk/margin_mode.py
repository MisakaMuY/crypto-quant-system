"""Explicit mode capability. A visible research option is not execution permission."""


def require_supported_margin(mode: str) -> None:
    if mode != "isolated":
        raise ValueError("CROSS_ACCOUNT_LIQUIDATION_MODEL_NOT_VALIDATED")
