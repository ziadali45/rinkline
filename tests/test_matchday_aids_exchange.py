"""Skate aids and skate exchange: sizing, cleaning, grade ceilings.

Handle bands are exact centimetres, a return without a clean blocks
the next allocation, and exchange money derives from the grade
fraction and the fifteen percent commission, never from typing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import skate_aids, skate_exchange
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def aid(ctx: Ctx, code: str = "AID-1", handle: str = "70") -> Record:
    return skate_aids.add_aid(
        ctx("manager"),
        {"code": code, "kind": "penguin", "handle_height_cm": handle, "max_skater_kg": "40"},
    )


def allocate(store: Store, aid_id: int, starts: str, ends: str, height: int = 120) -> Record:
    return skate_aids.allocate_aid(store, aid_id, "Learn to skate", height, starts, ends)


def listing(ctx: Ctx, store: Store) -> Record:
    check = skate_exchange.record_check(
        store, "skates", "B", "2027-01-05T09:00:00Z", "operator-one", "edges sound"
    )
    return skate_exchange.list_item(
        store,
        int(check["id"]),
        "Sam Seller",
        "skates",
        "B",
        "EU 38",
        10_000,
        4_500,
        "2027-01-05T10:00:00Z",
    )


def test_handle_band_is_exact_centimetres() -> None:
    assert skate_aids.handle_band_cm(120) == (66, 84)
    assert skate_aids.handle_band_cm(100) == (55, 70)
    assert skate_aids.aid_fits(66, 120) is True
    assert skate_aids.aid_fits(85, 120) is False
    with pytest.raises(ValidationError, match="skater_height_cm must be 60-220"):
        skate_aids.handle_band_cm(50)


def test_allocation_sizing_overlap_and_cleaning_gate(ctx_factory: Ctx, store: Store) -> None:
    row = aid(ctx_factory)
    with pytest.raises(ValidationError, match="outside the 88-112 cm band"):
        allocate(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z", height=160)
    first = allocate(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z")
    assert first["handle_band_cm"] == [66, 84]
    with pytest.raises(ConflictError, match="already allocated then"):
        allocate(store, int(row["id"]), "2027-01-10T10:30:00Z", "2027-01-10T11:30:00Z")
    skate_aids.return_(
        ctx_factory("operator"), {"id": str(first["id"]), "returned_at": "2027-01-10T11:00:00Z"}
    )
    with pytest.raises(ConflictError, match="needs a clean before reallocation"):
        allocate(store, int(row["id"]), "2027-01-10T12:00:00Z", "2027-01-10T13:00:00Z")
    skate_aids.record_cleaning(
        ctx_factory("operator"),
        {
            "aid_id": str(row["id"]),
            "cleaned_at": "2027-01-10T11:15:00Z",
            "method": "disinfect",
            "cleaner_name": "operator-one",
        },
    )
    second = allocate(store, int(row["id"]), "2027-01-10T12:00:00Z", "2027-01-10T13:00:00Z")
    assert second["status"] == "allocated"


def test_damage_repair_round_trip_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = aid(ctx_factory)
    damage = skate_aids.damage(
        ctx_factory("manager"),
        {
            "aid_id": str(row["id"]),
            "reported_at": "2027-01-12T09:00:00Z",
            "fault": "cracked runner",
        },
    )
    assert damage["aid_status"] == "damaged"
    with pytest.raises(ConflictError, match="is damaged"):
        allocate(store, int(row["id"]), "2027-01-12T10:00:00Z", "2027-01-12T11:00:00Z")
    with pytest.raises(ValidationError, match="must name the fix"):
        skate_aids.complete_repair(store, int(damage["id"]), " ", 1200, "2027-01-13T09:00:00Z")
    done = skate_aids.repair_done(
        ctx_factory("manager"),
        {
            "id": str(damage["id"]),
            "fix": "runner replaced",
            "cost_cents": "1200",
            "completed_at": "2027-01-13T09:00:00Z",
        },
    )
    assert done["aid_status"] == "available"
    report = skate_aids.aids_summary(store, JAN, MAR)
    assert report["repairs_opened"] == 1
    assert report["repair_cost_cents"] == 1200
    assert report["aids_available"] == 1
    assert report["aids_by_kind"]["penguin"] == 1
    for command in ("skateaids aid-add", "skateaids damage", "skateaids summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "skateaids aids")
    require_permission(ctx_factory("operator").actor, "skateaids allocate")


def test_exchange_ceilings_commission_and_expiry_dates() -> None:
    assert skate_exchange.max_asking_cents(10_000, "A") == 6_000
    assert skate_exchange.max_asking_cents(10_000, "B") == 4_500
    assert skate_exchange.max_asking_cents(10_000, "C") == 3_000
    assert skate_exchange.max_asking_cents(10_000, "D") == 0
    assert skate_exchange.commission_cents(4_000) == 600
    assert skate_exchange.commission_cents(3_333) == 500
    assert skate_exchange.listing_expiry("2027-01-05T10:00:00Z") == "2027-02-04T10:00:00Z"
    with pytest.raises(ValidationError, match="original_cents must be positive"):
        skate_exchange.max_asking_cents(0, "A")


def test_safety_kit_and_grade_d_never_list(ctx_factory: Ctx, store: Store) -> None:
    helmet = skate_exchange.check(
        ctx_factory("operator"),
        {
            "kind": "helmet",
            "grade": "A",
            "checked_at": "2027-01-05T09:00:00Z",
            "checker_name": "operator-one",
        },
    )
    assert helmet["status"] == "failed"
    assert helmet["sellable"] is False
    with pytest.raises(ValidationError, match="never resold"):
        skate_exchange.list_item(
            store,
            int(helmet["id"]),
            "Sam",
            "helmet",
            "A",
            "M",
            5_000,
            2_000,
            "2027-01-05T10:00:00Z",
        )
    worn = skate_exchange.record_check(
        store, "skates", "D", "2027-01-05T09:30:00Z", "operator-one", "boot split"
    )
    assert worn["status"] == "failed"
    with pytest.raises(ValidationError, match="grade D kit is unsellable"):
        skate_exchange.list_item(
            store,
            int(worn["id"]),
            "Sam",
            "skates",
            "D",
            "EU 38",
            10_000,
            100,
            "2027-01-05T10:00:00Z",
        )


def test_listing_sale_payout_and_expiry_sweep(ctx_factory: Ctx, store: Store) -> None:
    row = listing(ctx_factory, store)
    assert row["ceiling_cents"] == 4_500
    assert row["expires_at"] == "2027-02-04T10:00:00Z"
    with pytest.raises(ValidationError, match="passes the grade ceiling 4500"):
        check = skate_exchange.record_check(
            store, "stick", "B", "2027-01-06T09:00:00Z", "operator-one", ""
        )
        skate_exchange.list_item(
            store,
            int(check["id"]),
            "Jo",
            "stick",
            "B",
            "85 flex",
            10_000,
            4_501,
            "2027-01-06T10:00:00Z",
        )
    with pytest.raises(ValidationError, match="passes the asking price"):
        skate_exchange.sell_item(store, int(row["id"]), 4_501, "2027-01-20T10:00:00Z")
    sold = skate_exchange.sell(
        ctx_factory("manager"),
        {"id": str(row["id"]), "sale_cents": "4000", "sold_at": "2027-01-20T10:00:00Z"},
    )
    assert sold["commission_cents"] == 600
    assert sold["payout_cents"] == 3_400
    with pytest.raises(ConflictError, match="is sold"):
        skate_exchange.sell_item(store, int(row["id"]), 4_000, "2027-01-21T10:00:00Z")
    stale_check = skate_exchange.record_check(
        store, "bag", "C", "2027-01-05T09:00:00Z", "operator-one", ""
    )
    stale = skate_exchange.list_item(
        store,
        int(stale_check["id"]),
        "Kim",
        "bag",
        "C",
        "large",
        6_000,
        1_800,
        "2027-01-05T10:00:00Z",
    )
    expired = skate_exchange.expire_listings(store, datetime(2027, 2, 5, tzinfo=UTC))
    assert [item["id"] for item in expired] == [stale["id"]]
    report = skate_exchange.exchange_summary(store, JAN, MAR)
    assert report["listed"] == 2
    assert report["sold"] == 1
    assert report["expired"] == 1
    assert report["sales_cents"] == 4_000
    assert report["commission_cents"] == 600
    assert report["payout_cents"] == 3_400
    assert report["checks_failed"] == 0
    for command in ("exchange listings", "exchange sell", "exchange summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "exchange catalogue")
    require_permission(ctx_factory("operator").actor, "exchange check")
