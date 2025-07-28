"""Kit laundry: weighed loads, hygiene temperature, late credit.

The fee is the contract rate per kilogram rounded up with a
floor, detergent is soil basis points of the weight, a cold
wash under the hygiene minimum is refused, and collecting
after the promised turnaround earns an exact basis-point
credit recorded on the load.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import kit_laundry
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _contract(store: Store, team: str = "U16 Wolves") -> Record:
    return store.create(
        "laundry_contracts",
        {
            "team_name": team,
            "contact_email": "kit@wolves.example",
            "price_per_kg_cents": 450,
            "turnaround_hours": 24,
            "hygiene_temp_c": 60,
            "starts_at": "2027-01-01T00:00:00Z",
            "ends_at": "2027-06-01T00:00:00Z",
        },
    )


def test_fee_floor_and_rounding() -> None:
    assert kit_laundry.load_fee_cents(450, 20_000) == 9_000
    assert kit_laundry.load_fee_cents(450, 1_001) == 1_500
    assert kit_laundry.load_fee_cents(450, 10_001) == 4_501
    assert kit_laundry.quote_load(450, 20_000, "normal")["fee_cents"] == 9_000
    with pytest.raises(ValidationError, match="must be positive"):
        kit_laundry.load_fee_cents(0, 20_000)


def test_detergent_dose_by_soil() -> None:
    assert kit_laundry.detergent_grams(20_000, "light") == 160
    assert kit_laundry.detergent_grams(20_000, "normal") == 240
    assert kit_laundry.detergent_grams(20_000, "heavy") == 360
    assert kit_laundry.detergent_grams(100, "light") == 1
    with pytest.raises(ValidationError, match="unknown soil_level"):
        kit_laundry.detergent_grams(20_000, "filthy")


def test_decimal_kilograms_refuse_fractional_grams() -> None:
    assert kit_laundry.grams_from_kg(Decimal("20.500")) == 20_500
    with pytest.raises(ValidationError, match="whole number of grams"):
        kit_laundry.grams_from_kg(Decimal("20.0005"))
    with pytest.raises(ValidationError, match="must be positive"):
        kit_laundry.grams_from_kg(Decimal("0"))


def test_late_credit_basis_points() -> None:
    due = "2027-02-02T09:00:00Z"
    assert kit_laundry.late_credit_cents(9_000, due, "2027-02-02T09:00:00Z") == 0
    assert kit_laundry.late_credit_cents(9_000, due, "2027-02-02T09:00:01Z") == 900


def test_overlapping_team_contract_refused(store: Store) -> None:
    _contract(store)
    with pytest.raises(ConflictError, match="already has an active"):
        _contract(store, "u16 wolves")
    other = _contract(store, "U14 Bears")
    assert other["status"] == "active"


def test_receive_load_computes_dose_fee_and_promise(store: Store) -> None:
    contract = _contract(store)
    load = kit_laundry.receive_load(
        store, int(contract["id"]), "2027-02-01T09:00:00Z", 20_000, 25, "heavy", 65
    )
    assert load["detergent_grams"] == 360
    assert load["fee_cents"] == 9_000
    assert load["due_at"] == "2027-02-02T09:00:00Z"
    assert load["grams_per_item"] == 800
    assert load["team_name"] == "U16 Wolves"


def test_cold_wash_and_impossible_item_weight_refused(store: Store) -> None:
    contract = _contract(store)
    cid = int(contract["id"])
    with pytest.raises(ValidationError, match="hygiene minimum"):
        kit_laundry.receive_load(store, cid, "2027-02-01T09:00:00Z", 20_000, 25, "normal", 40)
    with pytest.raises(ValidationError, match="grams an item"):
        kit_laundry.receive_load(store, cid, "2027-02-01T09:00:00Z", 1_000, 25, "normal", 65)
    with pytest.raises(ConflictError, match="outside the contract window"):
        kit_laundry.receive_load(store, cid, "2027-07-01T09:00:00Z", 20_000, 25, "normal", 65)


def test_cycle_moves_load_and_machine_cannot_double_run(store: Store) -> None:
    contract = _contract(store)
    cid = int(contract["id"])
    first = kit_laundry.receive_load(store, cid, "2027-02-01T09:00:00Z", 20_000, 25, "normal", 65)
    second = kit_laundry.receive_load(store, cid, "2027-02-01T09:05:00Z", 10_000, 15, "light", 60)
    cycle = kit_laundry.run_cycle(
        store,
        int(first["id"]),
        "Washer 1",
        "2027-02-01T10:00:00Z",
        "2027-02-01T11:00:00Z",
        180,
    )
    assert cycle["cycle_minutes"] == 60
    assert cycle["litres_per_kg_tenths"] == 90
    assert store.get("laundry_loads", int(first["id"]))["status"] == "washing"
    with pytest.raises(ConflictError, match="already runs cycle"):
        kit_laundry.run_cycle(
            store,
            int(second["id"]),
            "Washer 1",
            "2027-02-01T10:30:00Z",
            "2027-02-01T11:30:00Z",
            120,
        )
    kit_laundry.run_cycle(
        store, int(second["id"]), "Washer 2", "2027-02-01T10:30:00Z", "2027-02-01T11:30:00Z", 120
    )


def _ready_load(store: Store, contract_id: int) -> Record:
    load = kit_laundry.receive_load(
        store, contract_id, "2027-02-01T09:00:00Z", 20_000, 25, "normal", 65
    )
    lid = int(load["id"])
    kit_laundry.run_cycle(
        store, lid, "Washer 1", "2027-02-01T10:00:00Z", "2027-02-01T11:00:00Z", 180
    )
    store.transition("laundry_loads", lid, "dried")
    store.transition("laundry_loads", lid, "ready")
    return store.get("laundry_loads", lid)


def test_collect_on_time_and_late(store: Store) -> None:
    contract = _contract(store)
    load = _ready_load(store, int(contract["id"]))
    collected = kit_laundry.collect_load(store, int(load["id"]), "2027-02-02T12:00:00Z")
    assert collected["late"] is True
    assert collected["credit_cents"] == 900
    assert collected["net_fee_cents"] == 8_100
    assert collected["status"] == "collected"


def test_claim_window_and_part_settlement(store: Store) -> None:
    contract = _contract(store)
    load = _ready_load(store, int(contract["id"]))
    lid = int(load["id"])
    kit_laundry.collect_load(store, lid, "2027-02-02T08:00:00Z")
    claim = store.create(
        "laundry_claims",
        {
            "load_id": lid,
            "item_label": "Home jersey 9",
            "kind": "lost",
            "claimed_cents": 8_000,
            "reported_at": "2027-02-10T09:00:00Z",
        },
    )
    part = kit_laundry.settle_claim(store, int(claim["id"]), 3_000)
    assert part["status"] == "open"
    assert part["outstanding_cents"] == 5_000
    with pytest.raises(ConflictError, match="over the claimed"):
        kit_laundry.settle_claim(store, int(claim["id"]), 5_001)
    done = kit_laundry.settle_claim(store, int(claim["id"]), 5_000)
    assert done["status"] == "settled"
    assert done["outstanding_cents"] == 0
    with pytest.raises(ConflictError, match="claims close 14 days"):
        store.create(
            "laundry_claims",
            {
                "load_id": lid,
                "item_label": "Away socks",
                "kind": "lost",
                "claimed_cents": 1_000,
                "reported_at": "2027-02-20T09:00:00Z",
            },
        )


def test_position_and_summary(store: Store) -> None:
    contract = _contract(store)
    cid = int(contract["id"])
    load = _ready_load(store, cid)
    kit_laundry.collect_load(store, int(load["id"]), "2027-02-03T09:00:00Z")
    position = kit_laundry.contract_position(store, cid)
    assert position["loads"] == 1
    assert position["weight_grams"] == 20_000
    assert position["fees_cents"] == 9_000
    assert position["credits_cents"] == 900
    assert position["net_fees_cents"] == 8_100
    summary = kit_laundry.laundry_summary(store, JAN, MAR)
    assert summary["loads"] == 1
    assert summary["detergent_grams"] == 240
    assert summary["water_litres"] == 180
    assert summary["contracts_active"] == 1


def test_laundry_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "kitlaundry quote")
    require_permission(ctx_factory("operator").actor, "kitlaundry load-receive")
    require_permission(ctx_factory("operator").actor, "kitlaundry collect")
    for command in ("kitlaundry contracts", "kitlaundry claims", "kitlaundry summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_overdue_loads_state_credit_due(store: Store) -> None:
    contract = _contract(store)
    load = kit_laundry.receive_load(
        store, int(contract["id"]), "2027-02-01T09:00:00Z", 20_000, 25, "normal", 65
    )
    assert kit_laundry.overdue_loads(store, datetime(2027, 2, 2, 9, tzinfo=UTC)) == []
    overdue = kit_laundry.overdue_loads(store, datetime(2027, 2, 3, 15, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["load_id"] == load["id"]
    assert overdue[0]["team_name"] == "U16 Wolves"
    assert overdue[0]["hours_overdue"] == 30
    assert overdue[0]["credit_due_cents"] == 900


def test_team_load_history_nets_credits(store: Store) -> None:
    contract = _contract(store)
    cid = int(contract["id"])
    load = _ready_load(store, cid)
    kit_laundry.collect_load(store, int(load["id"]), "2027-02-03T09:00:00Z")
    history = kit_laundry.team_load_history(store, cid, JAN, MAR)
    assert len(history) == 1
    assert history[0]["team_name"] == "U16 Wolves"
    assert history[0]["fee_cents"] == 9_000
    assert history[0]["net_fee_cents"] == 8_100
