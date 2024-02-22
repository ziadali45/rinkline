"""Lockers slice: prorated rent, deposits, capped overdue fees."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import lockers
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add(ctx: Ctx, label: str = "A-01", size: str = "small") -> Record:
    return lockers.add_locker(ctx("manager"), {"label": label, "size": size, "zone": "north"})


def assign(ctx: Ctx, locker: Record, days: str = "10") -> Record:
    return lockers.assign(
        ctx("operator"),
        {
            "id": str(locker["id"]),
            "holder_name": "Sam Skater",
            "assigned_at": "2027-01-01T09:00:00Z",
            "days": days,
        },
    )


def test_rent_proration_and_deposit_exact() -> None:
    assert lockers.rent_cents("small", 10) == 500
    assert lockers.rent_cents("small", 7) == 350
    assert lockers.rent_cents("large", 45) == 3_750
    assert lockers.rent_cents("large", 1) == 84  # ceil(2500/30)
    assert lockers.deposit_cents("small") == 1_500
    assert lockers.deposit_cents("large") == 3_750
    with pytest.raises(ValidationError, match="rent days"):
        lockers.rent_cents("small", 0)


def test_assign_sets_holder_dates_and_money(ctx_factory: Ctx) -> None:
    assigned = assign(ctx_factory, add(ctx_factory, size="large"), days="30")
    assert assigned["status"] == "occupied"
    assert assigned["rented_until"] == "2027-01-31T09:00:00Z"
    assert assigned["rent_cents"] == 2_500
    assert assigned["deposit_cents"] == 3_750
    with pytest.raises(ConflictError, match="is occupied"):
        assign(ctx_factory, assigned)


def test_release_on_time_refunds_whole_deposit(ctx_factory: Ctx) -> None:
    locker = assign(ctx_factory, add(ctx_factory))
    released = lockers.release(
        ctx_factory("operator"),
        {
            "id": str(locker["id"]),
            "released_at": "2027-01-11T09:00:00Z",
        },
    )
    assert released["status"] == "available"
    assert released["holder_name"] is None
    assert released["overdue_fee_cents"] == 0
    assert released["deposit_refund_cents"] == 1_500


def test_overdue_fee_per_started_day_capped_at_deposit(ctx_factory: Ctx) -> None:
    # Due 2027-01-11T09:00; releasing 2.5 days late costs 3 started days.
    assert lockers.overdue_fee_cents("2027-01-11T09:00:00Z", "2027-01-13T21:00:00Z", 1_500) == 300
    locker = assign(ctx_factory, add(ctx_factory))
    released = lockers.release(
        ctx_factory("operator"),
        {
            "id": str(locker["id"]),
            "released_at": "2027-03-01T09:00:00Z",
        },
    )
    assert released["overdue_fee_cents"] == 1_500  # capped, not 4900
    assert released["deposit_refund_cents"] == 0


def test_overdue_listing_as_of_date(ctx_factory: Ctx) -> None:
    assign(ctx_factory, add(ctx_factory, label="A-01"))
    assign(ctx_factory, add(ctx_factory, label="A-02"), days="60")
    rows = lockers.overdue(ctx_factory("operator"), {"at": "2027-01-21T09:00:00Z"})
    assert [row["label"] for row in rows] == ["A-01"]
    assert rows[0]["days_overdue"] == 10
    assert rows[0]["fee_if_released_cents"] == 1_000


def test_quote_and_sensitive_listing(ctx_factory: Ctx) -> None:
    quote = lockers.quote(ctx_factory("viewer"), {"size": "large", "days": "30"})
    assert quote["total_due_cents"] == 6_250
    assert not Actor(id=1, name="vic", role="viewer").can("lockers list")
    assert Actor(id=2, name="ola", role="operator").can("lockers list")
