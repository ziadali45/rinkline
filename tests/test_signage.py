"""Signage: legibility ratio, inspection clocks, orders, quotes.

Cap height, remedy days, and replacement cents are asserted
exactly; an order quote that differs from the computed quote
must be refused inside the transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import signage
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def sign(ctx: Ctx, code: str = "EXIT-1") -> Record:
    return signage.add_sign(
        ctx("manager"),
        {
            "code": code,
            "kind": "fire_exit",
            "location": "east door",
            "material": "aluminium",
            "cap_height_mm": "5",
            "viewing_distance_m": "40",
            "area_m2_tenths": "8",
        },
    )


def test_legibility_and_quote_arithmetic_exact() -> None:
    assert signage.required_cap_height_mm(40) == 10
    assert signage.required_cap_height_mm(41) == 11
    assert signage.required_cap_height_mm(1) == 1
    assert signage.is_legible(10, 40) is True
    assert signage.is_legible(9, 40) is False
    assert signage.replacement_cents(8, "aluminium") == 14400
    assert signage.replacement_cents(1, "vinyl") == 450
    with pytest.raises(ValidationError, match="unknown material"):
        signage.replacement_cents(8, "gold_leaf")


def test_remedy_clock_by_kind_and_condition() -> None:
    assert signage.remedy_days("fire_exit", "missing") == 2
    assert signage.remedy_days("fire_exit", "damaged") == 7
    assert signage.remedy_days("hazard", "missing") == 7
    assert signage.remedy_days("wayfinding", "damaged") == 30
    assert signage.remedy_days("wayfinding", "good") == 90
    assert signage.inspect_interval_days("fire_exit") == 30
    assert signage.inspect_interval_days("hazard") == 90
    assert signage.inspect_interval_days("price") == 365


def test_inspection_flags_illegible_critical(ctx_factory: Ctx) -> None:
    row = sign(ctx_factory)
    entry = signage.inspect(
        ctx_factory("operator"),
        {"sign_id": str(row["id"]), "inspected_at": "2027-04-01T09:00:00Z", "condition": "damaged"},
    )
    assert entry["legible"] is False
    assert entry["critical"] is True
    assert entry["remedy_due_at"] == "2027-04-08T09:00:00Z"
    assert entry["inspector"] == "operator-one"
    quote = signage.quote(ctx_factory("viewer"), {"sign_id": str(row["id"])})
    assert quote["required_cap_height_mm"] == 10
    assert quote["replacement_cents"] == 14400
    assert quote["remedy_days"] == 7
    restored = signage.restore(
        ctx_factory("manager"), {"id": str(row["id"]), "at": "2027-04-03T09:00:00Z"}
    )
    assert restored["status"] == "in_place"


def test_order_quote_must_match_computed_quote(ctx_factory: Ctx) -> None:
    row = sign(ctx_factory)
    with pytest.raises(ValidationError, match="computed quote 14400"):
        signage.add_order(
            ctx_factory("manager"),
            {
                "sign_id": str(row["id"]),
                "ordered_at": "2027-04-02T09:00:00Z",
                "supplier": "SignCo",
                "quoted_cents": "10000",
                "due_at": "2027-04-09T09:00:00Z",
            },
        )
    order = signage.add_order(
        ctx_factory("manager"),
        {
            "sign_id": str(row["id"]),
            "ordered_at": "2027-04-02T09:00:00Z",
            "supplier": "SignCo",
            "quoted_cents": "14400",
            "due_at": "2027-04-09T09:00:00Z",
        },
    )
    assert order["status"] == "ordered"


def test_receiving_order_restores_sign_and_records_lateness(ctx_factory: Ctx, store: Store) -> None:
    row = sign(ctx_factory)
    signage.inspect(
        ctx_factory("operator"),
        {"sign_id": str(row["id"]), "inspected_at": "2027-04-01T09:00:00Z", "condition": "missing"},
    )
    order = signage.add_order(
        ctx_factory("manager"),
        {
            "sign_id": str(row["id"]),
            "ordered_at": "2027-04-01T12:00:00Z",
            "supplier": "SignCo",
            "quoted_cents": "14400",
            "due_at": "2027-04-03T12:00:00Z",
        },
    )
    received = signage.receive(
        ctx_factory("manager"), {"id": str(order["id"]), "received_at": "2027-04-06T12:00:00Z"}
    )
    assert received["status"] == "received"
    assert received["late"] is True
    assert received["days_late"] == 3
    assert store.get("signs", int(row["id"]))["status"] == "in_place"


def test_overdue_never_inspected_and_summary(ctx_factory: Ctx, store: Store) -> None:
    sign(ctx_factory)
    overdue = signage.overdue_signs(store, datetime(2027, 4, 1, tzinfo=UTC))
    assert overdue[0]["code"] == "EXIT-1"
    assert overdue[0]["days_overdue"] is None
    report = signage.signage_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 12, 31, tzinfo=UTC)
    )
    assert report["signs"] == 1
    assert report["illegible"] == 1
    assert report["by_kind"]["fire_exit"] == 1
    assert report["by_kind"]["price"] == 0
    assert report["replacement_liability_cents"] == 0


def test_sensitive_signage_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("signage add", "signage orders", "signage order-receive", "signage summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "signage overdue")
    require_permission(ctx_factory("operator").actor, "signage inspect")
