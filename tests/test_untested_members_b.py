"""Sharpening operations: ready, collect, balance, lateness.

Split from the grouped members suite; party add-ons and lost
property now live in their own files. Assertions unchanged.
"""

from collections.abc import Callable

import pytest

from rinkline import (
    sharpening_ops,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _sharpening_order(
    store: Store, name: str, skate: str, service: str, received: str, deposit: int
) -> Record:
    return store.create(
        "sharpening_orders",
        {
            "customer_name": name,
            "skate_type": skate,
            "hollow_radius_tenths_mm": 120,
            "service": service,
            "deposit_cents": deposit,
            "received_at": received,
        },
    )


def test_sharpening_ready_collect_balance_and_lateness(ctx_factory: Ctx, store: Store) -> None:
    order = _sharpening_order(
        store, "Figure Fay", "figure", "standard", "2027-01-10T09:00:00Z", 500
    )
    assert order["price_cents"] == 1400  # standard plus figure surcharge
    assert order["promised_at"] == "2027-01-12T09:00:00Z"
    ctx = ctx_factory("operator")
    with pytest.raises(ConflictError, match="is received"):
        sharpening_ops.mark_ready(ctx, {"id": str(order["id"]), "at": "2027-01-11T09:00:00Z"})
    store.transition("sharpening_orders", int(order["id"]), "in_progress")
    with pytest.raises(ValidationError, match="before the order was received"):
        sharpening_ops.mark_ready(ctx, {"id": str(order["id"]), "at": "2027-01-10T08:00:00Z"})
    ready = sharpening_ops.mark_ready(ctx, {"id": str(order["id"]), "at": "2027-01-11T09:00:00Z"})
    assert ready["balance_due_cents"] == 900
    assert ready["late"] is False
    with pytest.raises(ValidationError, match="before the order was ready"):
        sharpening_ops.collect(ctx, {"id": str(order["id"]), "at": "2027-01-11T08:00:00Z"})
    collected = sharpening_ops.collect(ctx, {"id": str(order["id"]), "at": "2027-01-12T09:00:00Z"})
    assert collected["balance_paid_cents"] == 900
    express = _sharpening_order(store, "Express Ed", "hockey", "express", "2027-01-10T09:00:00Z", 0)
    store.transition("sharpening_orders", int(express["id"]), "in_progress")
    late = sharpening_ops.mark_ready(ctx, {"id": str(express["id"]), "at": "2027-01-10T14:00:00Z"})
    assert late["late"] is True  # promised in four hours, took five
    assert late["balance_due_cents"] == 2000


def test_sharpening_cancel_refunds_overdue_queue_revenue(ctx_factory: Ctx, store: Store) -> None:
    fresh = _sharpening_order(
        store, "Fresh Fred", "hockey", "standard", "2027-01-10T09:00:00Z", 600
    )
    midway = _sharpening_order(
        store, "Midway Meg", "hockey", "standard", "2027-01-10T09:00:00Z", 601
    )
    store.transition("sharpening_orders", int(midway["id"]), "in_progress")
    manager = ctx_factory("manager")
    # Before work starts the deposit returns whole; midway, half.
    assert sharpening_ops.cancel(manager, {"id": str(fresh["id"])})["refund_cents"] == 600
    half = sharpening_ops.cancel(manager, {"id": str(midway["id"])})
    assert half["refund_cents"] == 300
    assert half["refunded_cents"] == 300
    waiting = _sharpening_order(
        store, "Waiting Wes", "hockey", "express", "2027-01-12T09:00:00Z", 0
    )
    done = _sharpening_order(store, "Done Dana", "figure", "standard", "2027-01-10T09:00:00Z", 500)
    store.transition("sharpening_orders", int(done["id"]), "in_progress")
    ctx = ctx_factory("operator")
    sharpening_ops.mark_ready(ctx, {"id": str(done["id"]), "at": "2027-01-11T09:00:00Z"})
    with pytest.raises(ConflictError, match="ready order cannot be cancelled"):
        sharpening_ops.cancel(manager, {"id": str(done["id"])})
    sharpening_ops.collect(ctx, {"id": str(done["id"]), "at": "2027-01-12T09:00:00Z"})
    overdue = sharpening_ops.overdue(ctx, {"at": "2027-01-13T09:00:00Z"})
    assert [row["customer_name"] for row in overdue] == ["Waiting Wes"]
    assert overdue[0]["hours_overdue"] == 20.0  # promised Jan 12 13:00
    assert waiting["promised_at"] == "2027-01-12T13:00:00Z"
    queue = sharpening_ops.queue(ctx, {"at": "2027-01-13T09:00:00Z"})
    assert queue["open_by_status"] == {"received": 1, "in_progress": 0, "ready": 0}
    assert queue["oldest_wait_hours"] == 24.0
    revenue = sharpening_ops.revenue(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert revenue["orders_collected"] == 1
    assert revenue["revenue_cents"] == 1400
    assert revenue["deposits_cents"] == 500
    assert revenue["refunded_cents"] == 900
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "sharpening revenue")
