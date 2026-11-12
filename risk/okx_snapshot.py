"""USDT isolated risk inputs from parsed OKX observations, without order calls.

Liquidation bound follows OKX's published isolated USDT formula. Fees and a
funding reserve reduce the assumed collateral; future tier/rate changes and gaps
can still exceed estimates. Unknown inputs are errors, not optimistic defaults.
"""

from decimal import Decimal

from risk.circuit import CircuitState
from risk.pretrade import PretradeRequest


def number(value, *, signed=False, positive=False):
    if value in (None, "") or isinstance(value, bool):
        raise ValueError("Required OKX risk field unknown")
    result = Decimal(str(value))
    if not result.is_finite() or not signed and result < 0 or positive and result <= 0:
        raise ValueError("Invalid OKX risk number")
    return result


def build_okx_risk(
    *,
    now_ms: int,
    observed_ms: int,
    side: str,
    entry: Decimal,
    stop: Decimal,
    investment: Decimal,
    leverage: int,
    holding_ms: int,
    instrument: dict,
    balance: dict,
    fee: dict,
    funding: dict,
    tiers: list[dict],
    circuit: CircuitState,
    admitted: bool,
    flat_confirmed: bool,
    research_authorized: bool = False,
) -> PretradeRequest:
    if not 0 <= now_ms - observed_ms <= 10_000 or circuit.known_at_ms != observed_ms:
        raise ValueError("Risk snapshot stale or unrelated circuit")
    if flat_confirmed is not True or (admitted is not True and research_authorized is not True):
        raise ValueError("Confirmed flat account and evidence admission required")
    if type(leverage) is not int or not 1 <= leverage <= 100 or side not in {"LONG", "SHORT"}:
        raise ValueError("Invalid leverage or direction")
    if type(holding_ms) is not int or not 0 < holding_ms <= 14_400_000:
        raise ValueError("Unsupported holding horizon")
    number(entry, positive=True)
    number(stop, positive=True)
    number(investment, positive=True)
    if (
        instrument.get("instType") != "SWAP"
        or instrument.get("state") != "live"
        or instrument.get("ctType") != "linear"
        or instrument.get("settleCcy") != "USDT"
        or instrument.get("ctValCcy") != instrument["instId"].split("-")[0]
    ):
        raise ValueError("Not a verified USDT linear swap")
    contract = number(instrument.get("ctVal"), positive=True) * number(
        instrument.get("ctMult"), positive=True
    )
    step, minimum = (number(instrument.get(k), positive=True) for k in ("lotSz", "minSz"))
    tick = number(instrument.get("tickSz"), positive=True)
    if entry % tick or stop % tick:
        raise ValueError("Frozen levels must respect the exchange tick")
    details = balance.get("details", [])
    usdt = [row for row in details if row.get("ccy") == "USDT"]
    if len(usdt) != 1:
        raise ValueError("USDT equity unknown")
    equity = number(usdt[0].get("eq"), positive=True)
    available = min(investment, number(usdt[0].get("availEq")), number(usdt[0].get("availBal")))
    # OKX fees are signed: negative means charged, positive rebate is not assumed.
    taker = max(Decimal(0), -number(fee.get("takerU"), signed=True))
    if taker >= Decimal(".01"):
        raise ValueError("Fee magnitude unsupported")
    if (
        funding.get("instId") != instrument.get("instId")
        or not 0 <= now_ms - int(funding["ts"]) <= 60_000
    ):
        raise ValueError("Funding snapshot unknown or stale")
    cap = (
        max(Decimal(0), number(funding.get("maxFundingRate"), signed=True))
        if side == "LONG"
        else max(Decimal(0), -number(funding.get("minFundingRate"), signed=True))
    )
    from risk.funding_schedule import settlement_budget

    settlements = settlement_budget(funding, now_ms, holding_ms)
    funding_reserve = max(entry, stop) * contract * cap * settlements["count"]
    nominal = investment * min(3, leverage)
    maximum_contracts = nominal / (entry * contract)
    relevant = sorted(
        (row for row in tiers if number(row.get("minSz")) <= maximum_contracts),
        key=lambda row: number(row["minSz"]),
    )
    covered = Decimal(0)
    mmrs = []
    for tier in relevant:
        low, high = number(tier.get("minSz")), number(tier.get("maxSz"), positive=True)
        if low > covered or high <= low or number(tier.get("maxLever"), positive=True) < leverage:
            raise ValueError("Tier coverage or leverage unknown")
        covered = max(covered, high)
        mmrs.append(number(tier.get("mmr"), positive=True))
    if covered < maximum_contracts or not mmrs:
        raise ValueError("Position tiers do not cover the investment cap")
    maintenance = max(mmrs)
    collateral_per_unit = entry / leverage - entry * taker - funding_reserve / contract
    if collateral_per_unit <= 0 or maintenance + taker >= Decimal(1) / leverage:
        raise ValueError("No verified liquidation cushion")
    liquidation = (
        (entry - collateral_per_unit) / (1 - maintenance - taker)
        if side == "LONG"
        else (entry + collateral_per_unit) / (1 + maintenance + taker)
    )
    return PretradeRequest(
        equity=equity,
        available_margin=available,
        entry_limit=entry,
        stop_price=stop,
        contract_size=contract,
        quantity_step=step,
        minimum_quantity=minimum,
        minimum_notional=minimum * contract * entry,
        side=side,
        leverage=leverage,
        daily_loss_fraction=circuit.daily_loss_fraction,
        consecutive_losses=circuit.consecutive_losses,
        circuit_latched=circuit.latched,
        occupied_stop_risk=Decimal(0),
        remaining_nominal_budget=nominal,
        liquidation_bound=liquidation,
        liquidation_leverage=leverage,
        taker_fee=taker,
        estimated_funding_loss_per_contract=funding_reserve,
        maximum_holding_ms=holding_ms,
        strategy_admitted=admitted,
        demo_verified=True,
        atomic_stop_supported=True,
        trade_permission=True,
        withdrawal_permission=False,
        research_demo_authorized=research_authorized,
    )
