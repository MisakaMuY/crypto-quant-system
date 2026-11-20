"""Bind a historical protective fill to one owned entry and complete costs."""

from decimal import Decimal

from execution.settlement import closed_position_settlement


def verified_stop_settlement(
    intent: dict,
    reserved_at: int,
    stop_id: str,
    entry: dict,
    stop: dict,
    closing: dict,
    rows: list[dict],
    now: int,
    *,
    fills: list[dict] | None = None,
) -> dict | None:
    """Return evidence only for the entire original position, never an absent order.

    A stop's generated exchange order has a different client ID from a later
    reduce-only attempt. This proof does not declare that attempt rejected.
    """
    try:
        risk = intent["risk"]
        if risk["side"] not in {"LONG", "SHORT"}:
            return None
        instrument = intent["symbol"].replace("/USDT:USDT", "-USDT-SWAP")
        entry_side = "buy" if risk["side"] == "LONG" else "sell"
        exit_side = "sell" if entry_side == "buy" else "buy"
        quantity = Decimal(entry["accFillSz"])
        if not quantity.is_finite() or quantity <= 0:
            return None
        for order, side in ((entry, entry_side), (closing, exit_side)):
            if (
                order.get("instId") != instrument
                or order.get("tdMode") != "isolated"
                or order.get("posSide") != "net"
                or order.get("side") != side
                or order.get("state") != "filled"
                or Decimal(order["accFillSz"]) != quantity
                or Decimal(order["sz"]) != quantity
                or order.get("feeCcy") != "USDT"
            ):
                return None
        if (
            entry.get("clOrdId") != intent["client_id"]
            or entry.get("reduceOnly") not in (False, "false")
            or closing.get("reduceOnly") not in (True, "true")
            or not stop_id
            or stop.get("algoId") != stop_id
            or closing.get("algoId") != stop_id
            or not closing.get("ordId")
            or stop.get("ordId") != closing["ordId"]
            or stop.get("state") != "effective"
            or stop.get("failCode") != "0"
            or stop.get("instId") != instrument
            or stop.get("tdMode") != "isolated"
            or stop.get("posSide") != "net"
            or stop.get("side") != exit_side
            or stop.get("reduceOnly") not in (True, "true")
            or stop.get("slOrdPx") != "-1"
            or stop.get("slTriggerPxType") != "mark"
            or Decimal(stop["slTriggerPx"]) != Decimal(risk["stop_price"])
            or Decimal(stop["sz"]) != quantity
            or Decimal(stop["actualSz"]) != quantity
            or not reserved_at
            <= int(entry["cTime"])
            <= int(stop["triggerTime"])
            <= int(closing["uTime"])
            <= now
        ):
            return None
        opened_at = int(entry["cTime"])
        if fills is not None:
            owned = [f for f in fills if f.get("ordId") == entry.get("ordId")]
            if (
                not owned
                or len(fills) >= 100
                or len({f.get("tradeId") for f in owned}) != len(owned)
                or any(
                    not f.get("tradeId")
                    or f.get("clOrdId") != intent["client_id"]
                    or f.get("instId") != instrument
                    or f.get("side") != entry_side
                    or f.get("posSide") != "net"
                    or not opened_at
                    <= int(f["ts"])
                    <= int(stop["triggerTime"])
                    for f in owned
                )
                or sum((Decimal(f["fillSz"]) for f in owned), Decimal(0)) != quantity
            ):
                return None
            opened_at = min(int(f["ts"]) for f in owned)
        candidates = [
            row
            for row in rows
            if int(row.get("cTime", "-1")) == opened_at
            and int(row.get("uTime", "-1")) == int(closing["uTime"])
            and Decimal(row.get("openMaxPos", "-1")) == quantity
        ]
        matches = [
            closed_position_settlement(
                row,
                instrument=instrument,
                quantity=quantity,
                opened_after_ms=reserved_at,
                closed_before_ms=now,
            )
            for row in candidates
        ]
        if len(matches) != 1 or not matches[0].complete:
            return None
        settlement = matches[0]
        entry_price, exit_price = Decimal(entry["avgPx"]), Decimal(closing["avgPx"])
        gross = (exit_price - entry_price) * quantity * Decimal(risk["contract_size"])
        if risk["side"] == "SHORT":
            gross = -gross
        if (
            settlement.average_entry_price != entry_price
            or settlement.average_exit_price != exit_price
            or settlement.gross_pnl != gross
            or settlement.trading_fee != Decimal(entry["fee"]) + Decimal(closing["fee"])
        ):
            return None
        return dict(
            kind="OWNED_STOP_SETTLEMENT_V1",
            entry_client_id=intent["client_id"],
            symbol=intent["symbol"],
            stop_order_id=stop_id,
            exit_order_id=closing["ordId"],
            settlement=settlement,
            stop=stop,
            entry_order=entry,
            closing_order=closing,
            entry_fills=fills,
            position_opened_at_ms=opened_at,
        )
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None
