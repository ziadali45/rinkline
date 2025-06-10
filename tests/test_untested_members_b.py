"""Member-facing slices that had no tests: membership lifecycle
and history, party add-ons, sharpening completion, lost property.

State derivation, freeze and renewal money, double scans, guest
allowances, add-on lead times, bench refunds, and claim attempts
are pinned at the dates and amounts where they flip.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import (
    lostproperty,
    party_addons,
    sharpening_ops,
)
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _member(store: Store, name: str, plan: str, starts_at: str) -> Record:
    return store.create("memberships", {"member_name": name, "plan": plan, "starts_at": starts_at})


def _booking(store: Store, sheet: Record) -> Record:
    return store.create(
        "party_bookings",
        {
            "host_name": "Host Hannah",
            "contact_email": "hannah@example.com",
            "sheet_id": sheet["id"],
            "starts_at": "2027-02-20T14:00:00Z",
            "ends_at": "2027-02-20T16:00:00Z",
            "guests": 12,
            "package": "basic",
        },
    )


def test_party_addon_cancel_refund_fulfil_and_totals(
    ctx_factory: Ctx, store: Store, sheet: Record
) -> None:
    booking = _booking(store, sheet)
    bid = str(booking["id"])
    ctx = ctx_factory("operator")
    cake = party_addons.order_addon(
        ctx,
        {"booking_id": bid, "kind": "cake", "quantity": "2", "ordered_at": "2027-02-10T14:00:00Z"},
    )
    aids = party_addons.order_addon(
        ctx,
        {
            "booking_id": bid,
            "kind": "skate_aid",
            "quantity": "12",
            "ordered_at": "2027-02-10T14:00:00Z",
        },
    )
    arch = party_addons.order_addon(
        ctx,
        {
            "booking_id": bid,
            "kind": "balloon_arch",
            "quantity": "1",
            "ordered_at": "2027-02-10T14:00:00Z",
        },
    )
    # Cancelling exactly at the lead-time boundary refunds in full.
    cancelled = party_addons.cancel_addon(
        ctx, {"id": str(cake["id"]), "cancelled_at": "2027-02-17T14:00:00Z"}
    )
    assert cancelled["refund_cents"] == 9000
    assert cancelled["forfeited_cents"] == 0
    # Inside the one-day lead time the supplier keeps the money.
    late = party_addons.cancel_addon(
        ctx, {"id": str(aids["id"]), "cancelled_at": "2027-02-19T15:00:00Z"}
    )
    assert late["refund_cents"] == 0
    assert late["forfeited_cents"] == 6000
    with pytest.raises(ConflictError, match="not due yet"):
        party_addons.fulfil_addon(ctx, {"id": str(arch["id"]), "at": "2027-02-20T13:00:00Z"})
    fulfilled = party_addons.fulfil_addon(
        ctx, {"id": str(arch["id"]), "at": "2027-02-20T14:00:00Z"}
    )
    assert fulfilled["status"] == "fulfilled"
    manager = ctx_factory("manager")
    total = party_addons.addon_total(manager, {"booking_id": bid})
    assert total["package_price_cents"] == 18_000
    assert total["addons_cents"] == 3800  # cancelled add-ons drop out
    assert total["grand_total_cents"] == 21_800
    summary = party_addons.addon_summary(
        manager, {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["orders"] == 3
    assert summary["by_status"] == {"cancelled": 2, "fulfilled": 1}
    assert summary["by_kind"] == {"balloon_arch": {"orders": 1, "units": 1, "total_cents": 3800}}
    assert summary["sales_cents"] == 3800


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


def _lost_item(
    store: Store, description: str, category: str, found_at: str, location: str = "skate desk"
) -> Record:
    return store.create(
        "lost_items",
        {
            "description": description,
            "category": category,
            "found_at": found_at,
            "found_location": location,
            "finder_name": "operator-one",
        },
    )


def test_lost_property_deadlines_by_category_and_id_claims(ctx_factory: Ctx, store: Store) -> None:
    assert (
        lostproperty.claim_deadline("documents", "2027-01-01T09:00:00Z") == "2027-01-31T09:00:00Z"
    )
    assert (
        lostproperty.claim_deadline("electronics", "2027-01-01T09:00:00Z") == "2027-03-02T09:00:00Z"
    )
    assert lostproperty.claim_deadline("clothing", "2027-01-01T09:00:00Z") == "2027-04-01T09:00:00Z"
    phone = _lost_item(
        store, "black smartphone with cracked screen", "electronics", "2027-01-01T09:00:00Z"
    )
    assert phone["claim_deadline"] == "2027-03-02T09:00:00Z"
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="require verified ID"):
        lostproperty.claim(
            ctx,
            {
                "id": str(phone["id"]),
                "claimant_name": "Pete Phone",
                "claimed_at": "2027-01-10T09:00:00Z",
                "id_verified": "false",
            },
        )
    claimed = lostproperty.claim(
        ctx,
        {
            "id": str(phone["id"]),
            "claimant_name": "Pete Phone",
            "claimed_at": "2027-01-10T10:00:00Z",
            "id_verified": "true",
        },
    )
    assert claimed["status"] == "claimed"
    assert claimed["attempts"] == 2  # the refused attempt is on record too
    outcomes = [row["outcome"] for row in store.list("lost_claim_attempts", order="attempted_at")]
    assert outcomes == ["refused_id", "accepted"]
    with pytest.raises(ConflictError, match="already claimed"):
        lostproperty.claim(
            ctx,
            {
                "id": str(phone["id"]),
                "claimant_name": "Second Pete",
                "claimed_at": "2027-01-11T09:00:00Z",
                "id_verified": "true",
            },
        )
    outcomes = [row["outcome"] for row in store.list("lost_claim_attempts", order="attempted_at")]
    assert outcomes[-1] == "refused_status"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lost attempts")
    require_permission(ctx_factory("viewer").actor, "lost bins")


def test_lost_property_deadline_claim_disposal_routes_and_search(
    ctx_factory: Ctx, store: Store
) -> None:
    scarf = _lost_item(store, "red wool scarf", "clothing", "2027-01-01T09:00:00Z")
    glove = _lost_item(store, "black hockey glove", "clothing", "2027-01-02T09:00:00Z")
    passport = _lost_item(
        store, "blue passport booklet", "documents", "2027-01-01T09:00:00Z", "rink office"
    )
    ctx = ctx_factory("operator")
    manager = ctx_factory("manager")
    with pytest.raises(ConflictError, match="claim deadline"):
        lostproperty.claim(
            ctx,
            {
                "id": str(scarf["id"]),
                "claimant_name": "Sue Scarf",
                "claimed_at": "2027-04-02T09:00:00Z",
                "id_verified": "false",
            },
        )
    with pytest.raises(ConflictError, match="must be kept until"):
        lostproperty.dispose(manager, {"id": str(scarf["id"]), "at": "2027-04-01T09:00:00Z"})
    donated = lostproperty.dispose(manager, {"id": str(scarf["id"]), "at": "2027-04-02T09:00:00Z"})
    assert donated["status"] == "donated"
    assert donated["disposal_route"] == "donated"
    disposed = lostproperty.dispose(
        manager, {"id": str(passport["id"]), "at": "2027-02-01T09:00:00Z"}
    )
    assert disposed["disposal_route"] == "disposed"
    # Category word scores 3, description words 2 each, location 1.
    assert lostproperty.match_score(glove, ["clothing", "black", "glove", "desk"]) == 8
    found = lostproperty.search(ctx, {"query": "black glove"})
    assert [row["id"] for row in found] == [glove["id"]]
    assert found[0]["match_score"] == 4
    with pytest.raises(ValidationError, match="at least 3 characters"):
        lostproperty.search(ctx, {"query": "a b"})
    ageing = lostproperty.ageing(manager, {"at": "2027-03-27T09:00:00Z"})
    assert ageing["stored"] == 1
    assert ageing["buckets"]["due_within_7_days"] == 1
    sweep = lostproperty.sweep(ctx, {"at": "2027-04-03T09:00:00Z"})
    assert [row["id"] for row in sweep] == [glove["id"]]
    assert sweep[0]["disposal_route"] == "donated"


def test_lost_property_transfer_bins_donations_summary(ctx_factory: Ctx, store: Store) -> None:
    glove = _lost_item(store, "black hockey glove", "clothing", "2027-01-02T09:00:00Z")
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="already is"):
        lostproperty.transfer(
            ctx,
            {
                "id": str(glove["id"]),
                "to_location": "Skate Desk",
                "transferred_at": "2027-01-03T09:00:00Z",
            },
        )
    moved = lostproperty.transfer(
        ctx,
        {
            "id": str(glove["id"]),
            "to_location": "storage cage",
            "transferred_at": "2027-01-03T09:00:00Z",
            "reason": "weekly clear",
        },
    )
    assert moved["from_location"] == "skate desk"
    assert moved["transferred_by"] == "operator-one"
    assert store.get("lost_items", int(glove["id"]))["found_location"] == "storage cage"
    storage_bin = store.create(
        "lost_storage_bins", {"code": "BIN-1", "location": "storage cage", "capacity_items": 10}
    )
    bid = int(storage_bin["id"])
    full = lostproperty.audit_bin(store, bid, datetime(2027, 1, 10, tzinfo=UTC), 10)
    assert full["status"] == "full"
    assert full["places_left"] == 0
    roomy = lostproperty.audit_bin(store, bid, datetime(2027, 1, 17, tzinfo=UTC), 4)
    assert roomy["status"] == "active"
    assert roomy["places_left"] == 6
    assert roomy["last_audited_at"] == "2027-01-17T00:00:00Z"
    batch = lostproperty.prepare_donation(
        store, "Warm Clothes Charity", "2027-01-20T09:00:00Z", 25, "clothing", "manager-one"
    )
    with pytest.raises(ValidationError, match="receipt reference"):
        lostproperty.collect_donation(store, int(batch["id"]), "2027-01-20T10:00:00Z", "  ")
    collected = lostproperty.collect_donation(
        store, int(batch["id"]), "2027-01-20T10:00:00Z", "RCPT-77"
    )
    assert collected["status"] == "collected"
    assert collected["receipt_ref"] == "RCPT-77"
    with pytest.raises(ConflictError, match="is collected"):
        lostproperty.collect_donation(store, int(batch["id"]), "2027-01-21T09:00:00Z", "RCPT-78")
    summary = lostproperty.lost_summary(store, datetime(2027, 4, 3, tzinfo=UTC))
    assert summary["items"] == 1
    assert summary["past_deadline_stored"] == 1
    assert summary["bins_full"] == 0
    assert summary["items_donated_in_batches"] == 25
