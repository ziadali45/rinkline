"""Vending: slot-priced sales, capacity, cash reconciliation."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import vending
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def machine_with_slot(ctx: Ctx, quantity: str = "3") -> tuple[Record, Record]:
    machine = vending.add_machine(
        ctx("manager"), {"code": "VM-1", "location": "lobby", "kind": "drinks"}
    )
    slot = vending.add_slot(
        ctx("manager"),
        {
            "machine_id": str(machine["id"]),
            "slot_code": "A1",
            "product": "Water 500ml",
            "capacity": "20",
            "quantity": quantity,
            "price_cents": "150",
        },
    )
    return machine, slot


def sell(ctx: Ctx, slot: Record, payment: str = "cash") -> Record:
    return vending.sell(
        ctx("operator"),
        {"slot_id": str(slot["id"]), "sold_at": "2027-02-01T12:00:00Z", "payment": payment},
    )


def test_low_stock_quarter_rule() -> None:
    assert vending.is_low_stock(5, 20) is True
    assert vending.is_low_stock(6, 20) is False
    assert vending.is_low_stock(0, 20) is True


def test_sale_uses_slot_price_and_decrements(ctx_factory: Ctx) -> None:
    _machine, slot = machine_with_slot(ctx_factory)
    sale = sell(ctx_factory, slot)
    assert sale["price_cents"] == 150
    current = ctx_factory("manager").store.get("vending_slots", int(slot["id"]))
    assert current["quantity"] == 2
    rows = vending.low_stock(ctx_factory("operator"), {})
    assert [(row["slot_code"], row["quantity"]) for row in rows] == [("A1", 2)]


def test_empty_slot_and_fault_refuse_sales(ctx_factory: Ctx) -> None:
    machine, slot = machine_with_slot(ctx_factory, quantity="1")
    sell(ctx_factory, slot)
    with pytest.raises(ConflictError, match="is empty"):
        sell(ctx_factory, slot)
    vending.refill(
        ctx_factory("manager"),
        {
            "machine_id": str(machine["id"]),
            "refilled_at": "2027-02-01T13:00:00Z",
            "slot_id": str(slot["id"]),
            "units": "5",
            "cash_collected_cents": "0",
        },
    )
    vending.report_fault(
        ctx_factory("operator"),
        {"machine_id": str(machine["id"]), "fault": "jam", "at": "2027-02-01T14:00:00Z"},
    )
    with pytest.raises(ConflictError, match="is fault"):
        sell(ctx_factory, slot)
    vending.clear_fault(
        ctx_factory("manager"), {"machine_id": str(machine["id"]), "at": "2027-02-01T15:00:00Z"}
    )
    assert sell(ctx_factory, slot, payment="card")["payment"] == "card"


def test_refill_capacity_and_cash_cap(ctx_factory: Ctx) -> None:
    machine, slot = machine_with_slot(ctx_factory, quantity="18")
    with pytest.raises(ValidationError, match="passes slot capacity"):
        vending.refill(
            ctx_factory("manager"),
            {
                "machine_id": str(machine["id"]),
                "refilled_at": "2027-02-01T13:00:00Z",
                "slot_id": str(slot["id"]),
                "units": "3",
            },
        )
    sell(ctx_factory, slot)
    sell(ctx_factory, slot, payment="card")
    with pytest.raises(ValidationError, match="exceeds the 150 cents"):
        vending.refill(
            ctx_factory("manager"),
            {
                "machine_id": str(machine["id"]),
                "refilled_at": "2027-02-01T13:00:00Z",
                "cash_collected_cents": "151",
            },
        )
    collected = vending.refill(
        ctx_factory("manager"),
        {
            "machine_id": str(machine["id"]),
            "refilled_at": "2027-02-01T13:00:00Z",
            "cash_collected_cents": "150",
        },
    )
    assert collected["refilled_by"] == "manager-one"


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    _machine, slot = machine_with_slot(ctx_factory)
    sell(ctx_factory, slot)
    sell(ctx_factory, slot, payment="card")
    report = vending.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["revenue_cents"] == 300
    assert report["by_payment"]["cash"] == {"sales": 1, "revenue_cents": 150}
    assert report["cash_held_cents"] == 150
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "vending refill")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "vending sell")
