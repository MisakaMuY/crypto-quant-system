"""Venue labels and external funding inputs, independent of the replay algorithm."""

from __future__ import annotations

from dataclasses import dataclass

from validation_core.contracts import integer, required
from validation_core.replay import FundingEvent


@dataclass(frozen=True)
class VenueCostProfile:
    profile_id: str
    market_data_venue: str
    execution_venue: str
    fee_venue: str
    fee_source_uri: str
    funding_mode: str
    funding_venue: str
    funding_source_uri: str
    funding_interval_ms: int | None

    def __post_init__(self) -> None:
        for name in ("profile_id", "fee_source_uri", "funding_source_uri"):
            required(getattr(self, name))
        # prepare_local_case separately verifies the actual data adapter venue.
        if self.market_data_venue not in {"BINANCE_USDM", "OKX"}:
            raise ValueError("Unknown historical market venue")
        if self.execution_venue not in {"OKX", "BINANCE_USDM"}:
            raise ValueError("Unknown target venue")
        if any(
            x not in {"OKX", "BINANCE_USDM", "UNVERIFIED"}
            for x in (self.fee_venue, self.funding_venue)
        ):
            raise ValueError("Unknown cost venue")
        if self.funding_mode not in {"UNPRICED", "EXPLICIT_EVENTS"}:
            raise ValueError("Unknown funding mode")
        if self.funding_interval_ms is not None:
            integer(self.funding_interval_ms, "funding_interval_ms")
            if not self.funding_interval_ms:
                raise ValueError("Funding interval must be positive or null")

    def labels(self) -> tuple[str, ...]:
        flags = []
        if self.execution_venue != self.market_data_venue:
            flags.append("TARGET_VENUE_DIFFERS_FROM_HISTORICAL_DATA")
        if self.fee_venue == "UNVERIFIED":
            flags.append("FEE_VENUE_UNVERIFIED")
        priced_venues = [self.fee_venue]
        if self.funding_mode == "EXPLICIT_EVENTS":
            priced_venues.append(self.funding_venue)
            flags.append("EXPLICIT_FUNDING_INPUTS_NOT_VERIFIED_SETTLEMENT_DATA")
        if any(x not in {"UNVERIFIED", self.market_data_venue} for x in priced_venues):
            flags.append("CROSS_VENUE_COST_SCENARIO")
        return tuple(flags)


DEFAULT_COST_PROFILE = VenueCostProfile(
    "binance-history-okx-target-unverified-v1",
    "BINANCE_USDM",
    "OKX",
    "UNVERIFIED",
    "assumption://SimulationConfig/taker_fee",
    "UNPRICED",
    "BINANCE_USDM",
    "data-api://binance_um/funding",
    None,
)
OKX_COST_PROFILE = VenueCostProfile(
    "okx-public-history-research-unverified-costs-v1",
    "OKX",
    "OKX",
    "UNVERIFIED",
    "assumption://SimulationConfig/taker_fee",
    "UNPRICED",
    "OKX",
    "https://www.okx.com/docs-v5/en/#public-data-rest-api-get-funding-rate-history",
    None,
)


def validate_funding_inputs(
    profile: VenueCostProfile,
    events: tuple[FundingEvent, ...] | None,
    start_ms: int,
    end_ms: int,
) -> None:
    if profile.funding_mode == "UNPRICED":
        if events is not None:
            raise ValueError("UNPRICED mode cannot silently discard a funding input file")
        return
    if events is None:
        raise ValueError("EXPLICIT_EVENTS requires an explicit funding input file (may be empty)")
    previous = None
    for event in events:
        if not isinstance(event, FundingEvent):
            raise ValueError("External funding must contain FundingEvent records")
        if not start_ms <= event.timestamp_ms < end_ms:
            raise ValueError("External funding event outside evaluation window")
        if previous is not None and event.timestamp_ms <= previous:
            raise ValueError("External funding must be ordered and unique")
        previous = event.timestamp_ms
    # Cadence is descriptive, not a generator or evidence of complete coverage.
    # An empty file or a configured 1h/8h cadence never enables complete net returns.
