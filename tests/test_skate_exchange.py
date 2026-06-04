"""Skate exchange: grade ceilings, commission, and expiry.
Exchange tests, split verbatim from the grouped aids file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import skate_exchange
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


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
    report = skate_exchange.exchange_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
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
