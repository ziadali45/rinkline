"""Service layer for snow_clearance: transactional logic over ``snow_clearance_domain``.

Split from ``snow_clearance`` (snow clearance contracts: keeping the car park passable) so the
declarative and transactional half reads separately from the CLI
wiring; ``snow_clearance`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.snow_clearance_domain import CONTRACT_SPEC as CONTRACT_SPEC
from rinkline.snow_clearance_domain import CONTRACT_STATUSES as CONTRACT_STATUSES
from rinkline.snow_clearance_domain import LATE_CREDIT_BASIS_POINTS as LATE_CREDIT_BASIS_POINTS
from rinkline.snow_clearance_domain import MANDATORY_ZONE as MANDATORY_ZONE
from rinkline.snow_clearance_domain import MAX_DEPTH_MM as MAX_DEPTH_MM
from rinkline.snow_clearance_domain import MAX_RESPONSE_MINUTES as MAX_RESPONSE_MINUTES
from rinkline.snow_clearance_domain import MAX_TRIGGER_MM as MAX_TRIGGER_MM
from rinkline.snow_clearance_domain import MIN_TRIGGER_MM as MIN_TRIGGER_MM
from rinkline.snow_clearance_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.snow_clearance_domain import PRECAUTIONARY_BASIS_POINTS as PRECAUTIONARY_BASIS_POINTS
from rinkline.snow_clearance_domain import SPECS as SPECS
from rinkline.snow_clearance_domain import TOPUP_SPEC as TOPUP_SPEC
from rinkline.snow_clearance_domain import VISIT_KINDS as VISIT_KINDS
from rinkline.snow_clearance_domain import VISIT_SPEC as VISIT_SPEC
from rinkline.snow_clearance_domain import ZONES as ZONES
from rinkline.snow_clearance_domain import _check_contract as _check_contract
from rinkline.snow_clearance_domain import _check_visit as _check_visit
from rinkline.snow_clearance_domain import late_credit_cents as late_credit_cents
from rinkline.snow_clearance_domain import parse_zones as parse_zones
from rinkline.snow_clearance_domain import response_minutes as response_minutes
from rinkline.snow_clearance_domain import visit_rate_cents as visit_rate_cents
from rinkline.store import Record, Store


def log_visit(
    store: Store,
    contract_id: int,
    called_at: str,
    arrived_at: str,
    finished_at: str,
    depth_mm: int,
    zones_cleared: str,
    salt_kg: int,
) -> Record:
    """Log a visit; kind and completeness follow depth and zones."""
    contract = store.get_in("snow_contracts", contract_id, ("active",), "contract")
    cleared = parse_zones(zones_cleared)
    allowance = salt_allowance_kg(store, contract_id)
    used = salt_used_kg(store, contract_id)
    if used + salt_kg > allowance:
        raise ValidationError(
            f"salt allowance is {allowance} kg, {used} already spread; "
            "a manager top-up must land first"
        )
    kind = "triggered" if depth_mm >= int(contract["trigger_mm"]) else "precautionary"
    complete = MANDATORY_ZONE not in parse_zones(str(contract["zones"])) or (
        MANDATORY_ZONE in cleared
    )
    row = store.add(
        "snow_visits",
        contract_id=contract_id,
        called_at=called_at,
        arrived_at=arrived_at,
        finished_at=finished_at,
        depth_mm=depth_mm,
        zones_cleared=",".join(cleared),
        salt_kg=salt_kg,
        kind=kind,
        status="complete" if complete else "incomplete",
    )
    row["payable_cents"] = visit_payable_cents(store, int(row["id"]))
    return row


def visit_payable_cents(store: Store, visit_id: int) -> int:
    """What one visit earns: rate by kind, less any late credit."""
    visit = store.get("snow_visits", visit_id)
    if visit["status"] == "incomplete":
        return 0
    contract = store.get("snow_contracts", int(visit["contract_id"]))
    rate = visit_rate_cents(
        int(contract["visit_rate_cents"]), int(visit["depth_mm"]), int(contract["trigger_mm"])
    )
    credit = late_credit_cents(
        rate,
        response_minutes(str(visit["called_at"]), str(visit["arrived_at"])),
        int(contract["response_minutes"]),
    )
    return rate - credit


def complete_visit(store: Store, visit_id: int, zones_cleared: str) -> Record:
    """Finish an incomplete visit once the fire lane is cleared."""
    visit = store.get_in("snow_visits", visit_id, ("incomplete",), "visit")
    cleared = set(parse_zones(str(visit["zones_cleared"]))) | set(parse_zones(zones_cleared))
    if MANDATORY_ZONE not in cleared:
        raise ValidationError(f"the {MANDATORY_ZONE} must be cleared to complete the visit")
    return store.transition(
        "snow_visits", visit_id, "complete", {"zones_cleared": ",".join(sorted(cleared))}
    )


def salt_allowance_kg(store: Store, contract_id: int) -> int:
    """Contract allowance plus every approved top-up, in kilograms."""
    contract = store.get("snow_contracts", contract_id)
    topups = store.sum_field(
        "snow_salt_topups", "extra_kg", {"contract_id": contract_id, "status": "recorded"}
    )
    return int(contract["salt_allowance_kg"]) + topups


def salt_used_kg(store: Store, contract_id: int) -> int:
    """Salt spread across every logged visit on the contract."""
    return store.sum_field("snow_visits", "salt_kg", {"contract_id": contract_id})


def approve_salt_topup(
    store: Store, contract_id: int, extra_kg: int, approved_at: str, operator: str
) -> Record:
    """Approve extra salt past the allowance, by name, before spreading."""
    store.get_in("snow_contracts", contract_id, ("active",), "contract")
    return store.add(
        "snow_salt_topups",
        contract_id=contract_id,
        extra_kg=extra_kg,
        approved_at=approved_at,
        operator_name=operator,
    )


def contract_position(store: Store, contract_id: int) -> Record:
    """Visits, payable total, salt, and payments for one contract."""
    contract = store.get("snow_contracts", contract_id)
    visits = store.list("snow_visits", where={"contract_id": contract_id})
    payable = sum(visit_payable_cents(store, int(row["id"])) for row in visits)
    paid = store.sum_field(
        "snow_payments", "amount_cents", {"contract_id": contract_id, "status": "recorded"}
    )
    return {
        "contract_id": contract_id,
        "status": contract["status"],
        "visits": len(visits),
        "triggered_visits": sum(1 for row in visits if row["kind"] == "triggered"),
        "precautionary_visits": sum(1 for row in visits if row["kind"] == "precautionary"),
        "incomplete_visits": sum(1 for row in visits if row["status"] == "incomplete"),
        "payable_cents": payable,
        "paid_cents": paid,
        "outstanding_cents": payable - paid,
        "salt_used_kg": salt_used_kg(store, contract_id),
        "salt_allowance_kg": salt_allowance_kg(store, contract_id),
    }


def pay_contract(
    store: Store, contract_id: int, amount_cents: int, paid_at: str, operator: str
) -> Record:
    """Pay the contractor, never past what visits have earned."""
    position = contract_position(store, contract_id)
    if amount_cents > int(position["outstanding_cents"]):
        raise ValidationError(
            f"payment passes the {position['outstanding_cents']} cents outstanding"
        )
    return store.add(
        "snow_payments",
        contract_id=contract_id,
        amount_cents=amount_cents,
        paid_at=paid_at,
        operator_name=operator,
    )


def close_contract(store: Store, contract_id: int, at: str) -> Record:
    """Close after the season with no incomplete visit outstanding."""
    contract = store.get_in("snow_contracts", contract_id, ("active",), "contract")
    if parse_ts(at, "at") < parse_ts(str(contract["season_ends_at"]), "season_ends_at"):
        raise ConflictError(f"the season runs until {contract['season_ends_at']}")
    position = contract_position(store, contract_id)
    if int(position["incomplete_visits"]):
        raise ConflictError("incomplete visits remain; the fire lane comes first")
    return store.transition("snow_contracts", contract_id, "closed")


def snow_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Contracts, visits by kind, salt, and money over a window."""
    w = store.window(start, end)
    visits = w.rows("snow_visits", "called_at")
    return {
        "contracts": w.count("snow_contracts", "season_starts_at"),
        "visits": len(visits),
        "triggered_visits": sum(1 for row in visits if row["kind"] == "triggered"),
        "precautionary_visits": sum(1 for row in visits if row["kind"] == "precautionary"),
        "incomplete_visits": sum(1 for row in visits if row["status"] == "incomplete"),
        "deepest_mm": max((int(row["depth_mm"]) for row in visits), default=0),
        "salt_kg": w.total("snow_visits", "salt_kg", "called_at"),
        "payable_cents": sum(visit_payable_cents(store, int(row["id"])) for row in visits),
        "paid_cents": w.total("snow_payments", "amount_cents", "paid_at"),
    }
