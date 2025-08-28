"""Service layer for kit_laundry: transactional domain logic.

Constants, pure rules, validators, and specs live in
``kit_laundry_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.kit_laundry_domain import (
    CLAIM_KINDS,
    CLAIM_SPEC,
    CLAIM_WINDOW_DAYS,
    CONTRACT_SPEC,
    CYCLE_SPEC,
    DOSE_BASIS_POINTS,
    LATE_CREDIT_BASIS_POINTS,
    LOAD_SPEC,
    LOAD_STATUSES,
    MAX_ITEMS_PER_LOAD,
    MAX_LOAD_GRAMS,
    MIN_ITEM_GRAMS,
    MINIMUM_FEE_CENTS,
    SOIL_LEVELS,
    SPECS,
    detergent_grams,
    grams_from_kg,
    late_credit_cents,
    load_fee_cents,
)
from rinkline.store import Record, Store

__all__ = (
    "CLAIM_KINDS",
    "CLAIM_SPEC",
    "CLAIM_WINDOW_DAYS",
    "CONTRACT_SPEC",
    "CYCLE_SPEC",
    "DOSE_BASIS_POINTS",
    "LATE_CREDIT_BASIS_POINTS",
    "LOAD_SPEC",
    "LOAD_STATUSES",
    "MAX_ITEMS_PER_LOAD",
    "MAX_LOAD_GRAMS",
    "MINIMUM_FEE_CENTS",
    "MIN_ITEM_GRAMS",
    "SOIL_LEVELS",
    "SPECS",
    "collect_load",
    "contract_position",
    "detergent_grams",
    "grams_from_kg",
    "late_credit_cents",
    "laundry_summary",
    "load_fee_cents",
    "overdue_loads",
    "quote_load",
    "receive_load",
    "run_cycle",
    "settle_claim",
    "team_load_history",
)


def receive_load(
    store: Store,
    contract_id: int,
    received_at: str,
    weight_grams: int,
    item_count: int,
    soil_level: str,
    wash_temp_c: int,
) -> Record:
    """Receive a weighed load; dose, fee, and promise are computed."""
    received = parse_ts(received_at, "received_at")
    contract = store.get("laundry_contracts", contract_id)
    row = store.add(
        "laundry_loads",
        contract_id=contract_id,
        received_at=received_at,
        weight_grams=weight_grams,
        item_count=item_count,
        soil_level=soil_level,
        wash_temp_c=wash_temp_c,
        detergent_grams=detergent_grams(weight_grams, soil_level),
        fee_cents=load_fee_cents(int(contract["price_per_kg_cents"]), weight_grams),
        due_at=format_ts(received + timedelta(hours=int(contract["turnaround_hours"]))),
    )
    row["team_name"] = contract["team_name"]
    row["grams_per_item"] = weight_grams // item_count if item_count else 0
    return row


def run_cycle(
    store: Store,
    load_id: int,
    machine_label: str,
    started_at: str,
    finished_at: str,
    water_litres: int,
) -> Record:
    """Record a machine cycle and move the load into washing."""
    load = store.get("laundry_loads", load_id)
    with store.transaction():
        row = store.add(
            "laundry_cycles",
            load_id=load_id,
            machine_label=machine_label,
            started_at=started_at,
            finished_at=finished_at,
            water_litres=water_litres,
        )
        if load["status"] == "received":
            store.transition("laundry_loads", load_id, "washing")
    minutes = int(
        (parse_ts(finished_at, "finished_at") - parse_ts(started_at, "started_at")).total_seconds()
        // 60
    )
    row["cycle_minutes"] = minutes
    row["litres_per_kg_tenths"] = water_litres * 10_000 // int(load["weight_grams"])
    return row


def collect_load(store: Store, load_id: int, collected_at: str) -> Record:
    """Collect a ready load; lateness earns the recorded credit."""
    parse_ts(collected_at, "collected_at")
    load = store.get_in("laundry_loads", load_id, ("ready",), "laundry load")
    credit = late_credit_cents(int(load["fee_cents"]), str(load["due_at"]), collected_at)
    row = store.transition(
        "laundry_loads",
        load_id,
        "collected",
        {"collected_at": collected_at, "credit_cents": credit},
    )
    row["net_fee_cents"] = int(load["fee_cents"]) - credit
    row["late"] = credit > 0
    return row


def settle_claim(store: Store, claim_id: int, amount_cents: int) -> Record:
    """Settle part or all of a claim; full settlement closes it."""
    if amount_cents < 1:
        raise ValidationError("amount_cents must be at least 1")
    claim = store.get_in("laundry_claims", claim_id, ("open",), "laundry claim")
    settled = int(claim["settled_cents"]) + amount_cents
    if settled > int(claim["claimed_cents"]):
        raise ConflictError(
            f"settlements would reach {settled} cents, over the claimed {claim['claimed_cents']}"
        )
    if settled == int(claim["claimed_cents"]):
        row = store.transition("laundry_claims", claim_id, "settled", {"settled_cents": settled})
    else:
        row = store.patch("laundry_claims", claim_id, settled_cents=settled)
    row["outstanding_cents"] = int(claim["claimed_cents"]) - settled
    return row


def contract_position(store: Store, contract_id: int) -> Record:
    """Loads, weight, fees, credits, and open claims (manager)."""
    contract = store.get("laundry_contracts", contract_id)
    loads = store.list("laundry_loads", where={"contract_id": contract_id})
    load_ids = {int(row["id"]) for row in loads}
    claims = [row for row in store.list("laundry_claims") if int(row["load_id"]) in load_ids]
    fees = commands.total_cents(loads, "fee_cents")
    credits = commands.total_cents(loads, "credit_cents")
    return {
        "contract_id": contract_id,
        "team_name": contract["team_name"],
        "status": contract["status"],
        "loads": len(loads),
        "weight_grams": commands.total_cents(loads, "weight_grams"),
        "items": commands.total_cents(loads, "item_count"),
        "fees_cents": fees,
        "credits_cents": credits,
        "net_fees_cents": fees - credits,
        "open_claims": commands.count_where(claims, "status", "open"),
        "claims_outstanding_cents": sum(
            int(row["claimed_cents"]) - int(row["settled_cents"])
            for row in claims
            if row["status"] == "open"
        ),
    }


def laundry_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loads, water, detergent, and claim money over a window."""
    loads = store.between("laundry_loads", "received_at", start, end)
    cycles = store.between("laundry_cycles", "started_at", start, end, where={"status": "recorded"})
    claims = store.between("laundry_claims", "reported_at", start, end)
    return {
        "loads": len(loads),
        "loads_by_status": commands.counts_by(loads, "status", LOAD_STATUSES),
        "weight_grams": commands.total_cents(loads, "weight_grams"),
        "detergent_grams": commands.total_cents(loads, "detergent_grams"),
        "fees_cents": commands.total_cents(loads, "fee_cents"),
        "credits_cents": commands.total_cents(loads, "credit_cents"),
        "cycles": len(cycles),
        "water_litres": commands.total_cents(cycles, "water_litres"),
        "claims_open": commands.count_where(claims, "status", "open"),
        "contracts_active": store.count("laundry_contracts", {"status": "active"}),
    }


def quote_load(price_per_kg_cents: int, weight_grams: int, soil_level: str) -> Record:
    """Fee and detergent for a weighed load (viewer)."""
    return {
        "price_per_kg_cents": price_per_kg_cents,
        "weight_grams": weight_grams,
        "soil_level": soil_level,
        "detergent_grams": detergent_grams(weight_grams, soil_level),
        "fee_cents": load_fee_cents(price_per_kg_cents, weight_grams),
    }


def overdue_loads(store: Store, at: datetime) -> list[Record]:
    """Uncollected loads past their turnaround promise at a date.

    The credit is stated before collection so the desk can see
    what lateness already costs, in exact cents per load.
    """
    rows: list[Record] = []
    for load in store.list("laundry_loads", order="due_at"):
        if load["status"] in ("collected", "rejected"):
            continue
        due = parse_ts(str(load["due_at"]))
        if at <= due:
            continue
        contract = store.get("laundry_contracts", int(load["contract_id"]))
        rows.append(
            {
                "load_id": load["id"],
                "team_name": contract["team_name"],
                "status": load["status"],
                "due_at": load["due_at"],
                "hours_overdue": int((at - due).total_seconds() // 3_600),
                "credit_due_cents": late_credit_cents(
                    int(load["fee_cents"]), str(load["due_at"]), format_ts(at)
                ),
            }
        )
    return rows


def team_load_history(
    store: Store, contract_id: int, start: datetime, end: datetime
) -> list[Record]:
    """One contract's loads in a window with net fees stated.

    The team manager asking what the kit cost this month gets
    load by load answers, credits already taken off, rather
    than a single total nobody can tie to a match.
    """
    contract = store.get("laundry_contracts", contract_id)
    loads = store.between(
        "laundry_loads", "received_at", start, end, where={"contract_id": contract_id}
    )
    return [
        {
            "load_id": load["id"],
            "team_name": contract["team_name"],
            "received_at": load["received_at"],
            "weight_grams": load["weight_grams"],
            "item_count": load["item_count"],
            "status": load["status"],
            "fee_cents": load["fee_cents"],
            "credit_cents": load["credit_cents"],
            "net_fee_cents": int(load["fee_cents"]) - int(load["credit_cents"]),
        }
        for load in loads
    ]
