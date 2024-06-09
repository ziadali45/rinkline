"""Gear hire: deposits, late caps, damage routing, lost charges."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import gear_hire
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_item(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "code": "HELM-01",
        "kind": "helmet",
        "size_label": "M",
        "condition": "good",
        "replacement_cents": "9000",
    }
    args.update(overrides)
    return gear_hire.add_item(ctx("manager"), args)


def hire(ctx: Ctx, item: Record) -> Record:
    return gear_hire.hire(
        ctx("operator"),
        {
            "item_id": str(item["id"]),
            "customer_name": "Sam Skater",
            "hired_at": "2027-01-10T10:00:00Z",
            "due_at": "2027-01-11T10:00:00Z",
        },
    )


def test_fee_and_late_arithmetic() -> None:
    # One started day of helmet hire; 25 hours is two started days.
    assert gear_hire.hire_fee_cents("helmet", "2027-01-10T10:00:00Z", "2027-01-11T10:00:00Z") == 400
    assert gear_hire.hire_fee_cents("helmet", "2027-01-10T10:00:00Z", "2027-01-11T11:00:00Z") == 800
    assert gear_hire.late_fee_cents("helmet", "2027-01-11T10:00:00Z", "2027-01-11T12:30:00Z") == 300
    # Late fee caps at the 3000 deposit however late it gets.
    assert (
        gear_hire.late_fee_cents("helmet", "2027-01-11T10:00:00Z", "2027-02-11T10:00:00Z") == 3_000
    )
    with pytest.raises(ValidationError, match="may not pass 7 days"):
        gear_hire.hire_fee_cents("helmet", "2027-01-01T10:00:00Z", "2027-01-20T10:00:00Z")


def test_hire_return_clean_refunds_deposit(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    entry = hire(ctx_factory, item)
    assert entry["deposit_cents"] == 3_000
    assert entry["hire_fee_cents"] == 400
    assert entry["total_due_cents"] == 3_400
    with pytest.raises(ConflictError, match="not hireable"):
        hire(ctx_factory, item)
    returned = gear_hire.return_gear(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "returned_at": "2027-01-11T09:00:00Z"},
    )
    assert returned["deposit_refund_cents"] == 3_000
    assert returned["late_fee_cents"] == 0
    shelf = gear_hire.list_items(ctx_factory("viewer"), {"status": "available"})
    assert [row["code"] for row in shelf] == ["HELM-01"]


def test_damage_and_late_eat_deposit_item_to_maintenance(
    ctx_factory: Ctx,
) -> None:
    item = add_item(ctx_factory)
    entry = hire(ctx_factory, item)
    with pytest.raises(ValidationError, match="the deposit"):
        gear_hire.return_gear(
            ctx_factory("operator"),
            {
                "id": str(entry["id"]),
                "returned_at": "2027-01-11T12:00:00Z",
                "damage_fee_cents": "3001",
            },
        )
    returned = gear_hire.return_gear(
        ctx_factory("operator"),
        {
            "id": str(entry["id"]),
            "returned_at": "2027-01-11T12:30:00Z",
            "damage_fee_cents": "1000",
        },
    )
    assert returned["late_fee_cents"] == 300
    assert returned["deposit_refund_cents"] == 1_700
    maintenance = gear_hire.list_items(ctx_factory("viewer"), {"status": "maintenance"})
    assert maintenance[0]["condition"] == "damaged"
    back = gear_hire.back_in_service(
        ctx_factory("operator"), {"id": str(item["id"]), "condition": "worn"}
    )
    assert back["status"] == "available"
    assert back["condition"] == "worn"


def test_overdue_and_lost_charge(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory, replacement_cents="2000")
    entry = hire(ctx_factory, item)
    overdue = gear_hire.overdue(ctx_factory("operator"), {"at": "2027-01-12T10:00:00Z"})
    assert len(overdue) == 1
    assert overdue[0]["hours_overdue"] == 24.0
    assert overdue[0]["late_fee_so_far_cents"] == 2_400
    lost = gear_hire.mark_lost(
        ctx_factory("operator"), {"id": str(entry["id"]), "at": "2027-01-15T10:00:00Z"}
    )
    # Charge is the lesser of replacement (2000) and deposit (3000).
    assert lost["lost_charge_cents"] == 2_000
    assert lost["deposit_refund_cents"] == 1_000
    summary = gear_hire.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["by_kind"]["helmet"]["fee_cents"] == 400
    assert summary["items_by_status"] == {"lost": 1}
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "gear summary")
