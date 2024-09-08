"""Cash: denomination counts, variance flags, deposit reconciliation."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import cash_handling
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def till(ctx: Ctx, float_cents: str = "20000") -> Record:
    return cash_handling.add_till(
        ctx("manager"), {"name": "Front desk", "location": "lobby", "float_cents": float_cents}
    )


def count(ctx: Ctx, entry: Record, expected: str, **pieces: str) -> Record:
    values = {
        "till_id": str(entry["id"]),
        "counted_at": "2027-02-01T22:00:00Z",
        "expected_cents": expected,
    }
    values.update(pieces)
    return cash_handling.count_till(ctx("operator"), values)


def test_breakdown_total_and_flags() -> None:
    breakdown = {"notes_50": 2, "notes_20": 3, "coins_50": 4, "coins_1": 7}
    assert cash_handling.counted_total_cents(breakdown) == 16_207
    assert cash_handling.variance_flag(0) == "clear"
    assert cash_handling.variance_flag(-500) == "noted"
    assert cash_handling.variance_flag(-501) == "investigate"
    assert cash_handling.variance_flag(900) == "investigate"


def test_count_stamps_actor_and_variance(ctx_factory: Ctx) -> None:
    entry = till(ctx_factory)
    counted = count(ctx_factory, entry, "45000", notes_100="4", notes_20="2", coins_100="3")
    assert counted["counted_cents"] == 44_300
    assert counted["variance_cents"] == -700
    assert counted["flag"] == "investigate"
    assert counted["counted_by"] == "operator-one"


def test_deposit_capped_above_float(ctx_factory: Ctx) -> None:
    entry = till(ctx_factory)
    count(ctx_factory, entry, "50000", notes_100="5")
    with pytest.raises(ValidationError, match="above float \\(30000 cents\\)"):
        cash_handling.prepare_deposit(
            ctx_factory("manager"),
            {
                "till_id": str(entry["id"]),
                "prepared_at": "2027-02-02T09:00:00Z",
                "amount_cents": "30001",
                "bag_reference": "BAG-1",
            },
        )
    bag = cash_handling.prepare_deposit(
        ctx_factory("manager"),
        {
            "till_id": str(entry["id"]),
            "prepared_at": "2027-02-02T09:00:00Z",
            "amount_cents": "30000",
            "bag_reference": "BAG-1",
        },
    )
    position = cash_handling.till_position(ctx_factory("manager"), {"till_id": str(entry["id"])})
    assert position["available_to_deposit_cents"] == 30_000
    assert position["deposits_in_transit_cents"] == 30_000
    cash_handling.bank_deposit(
        ctx_factory("manager"), {"id": str(bag["id"]), "at": "2027-02-02T11:00:00Z"}
    )
    done = cash_handling.reconcile(
        ctx_factory("manager"), {"id": str(bag["id"]), "statement_cents": "29850"}
    )
    assert done["status"] == "reconciled"
    assert done["shortfall_cents"] == 150


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry = till(ctx_factory)
    count(ctx_factory, entry, "50000", notes_100="5")
    count(ctx_factory, entry, "50000", notes_100="4", notes_50="1")
    report = cash_handling.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["counts"] == 2
    assert report["net_variance_cents"] == -5_000
    assert report["investigations"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "cash deposit")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "cash count")
    require_permission(ctx_factory("viewer").actor, "cash catalogue")
