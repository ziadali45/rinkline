"""Memberships slice: computed expiry, freeze allowance, renewal price."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import memberships
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def start(ctx: Ctx, plan: str = "monthly", starts: str = "2027-01-01T00:00:00Z") -> Record:
    return memberships.add_membership(
        ctx("operator"),
        {
            "member_name": "Sam Skater",
            "plan": plan,
            "starts_at": starts,
        },
    )


def test_plan_expiry_and_price_are_computed(ctx_factory: Ctx) -> None:
    monthly = start(ctx_factory)
    assert monthly["expires_at"] == "2027-01-31T00:00:00Z"  # 30 days
    assert monthly["price_cents"] == 4_500
    annual = start(ctx_factory, plan="annual")
    assert annual["expires_at"] == "2028-01-01T00:00:00Z"  # 365 days
    assert memberships.expiry_for("quarterly", "2027-01-01T00:00:00Z") == ("2027-04-01T00:00:00Z")


def test_state_at_explicit_dates(ctx_factory: Ctx) -> None:
    member = start(ctx_factory)

    def state(at: str) -> Record:
        return memberships.check(ctx_factory("operator"), {"id": str(member["id"]), "at": at})

    assert state("2027-01-15T00:00:00Z")["state"] == "active"
    grace = state("2027-02-03T00:00:00Z")
    assert grace["state"] == "grace" and grace["entry_allowed"] is True
    expired = state("2027-02-08T00:00:00Z")
    assert expired["state"] == "expired" and expired["entry_allowed"] is False


def test_freeze_pushes_expiry_and_is_capped(ctx_factory: Ctx) -> None:
    member = start(ctx_factory, plan="quarterly")
    frozen = memberships.freeze(
        ctx_factory("operator"),
        {
            "id": str(member["id"]),
            "days": "14",
            "at": "2027-01-10T00:00:00Z",
        },
    )
    assert frozen["expires_at"] == "2027-04-15T00:00:00Z"  # 2027-04-01 + 14d
    assert frozen["frozen_until"] == "2027-01-24T00:00:00Z"
    assert memberships.membership_state(frozen, "2027-01-20T00:00:00Z") == "frozen"
    with pytest.raises(ValidationError, match="at least 7 days"):
        memberships.freeze(
            ctx_factory("operator"),
            {
                "id": str(member["id"]),
                "days": "3",
                "at": "2027-02-01T00:00:00Z",
            },
        )
    with pytest.raises(ValidationError, match="allowance is 30"):
        memberships.freeze(
            ctx_factory("operator"),
            {
                "id": str(member["id"]),
                "days": "20",
                "at": "2027-02-01T00:00:00Z",
            },
        )


def test_early_renewal_discounted_and_extends_from_expiry(ctx_factory: Ctx) -> None:
    member = start(ctx_factory)
    renewed = memberships.renew(
        ctx_factory("manager"),
        {
            "id": str(member["id"]),
            "at": "2027-01-20T00:00:00Z",
        },
    )
    assert renewed["expires_at"] == "2027-03-02T00:00:00Z"  # old expiry + 30d
    assert renewed["price_cents"] == 4_050  # 4500 less 10%


def test_late_renewal_full_price_from_renewal_date(ctx_factory: Ctx) -> None:
    member = start(ctx_factory)
    renewed = memberships.renew(
        ctx_factory("manager"),
        {
            "id": str(member["id"]),
            "at": "2027-03-01T00:00:00Z",
            "plan": "quarterly",
        },
    )
    assert renewed["expires_at"] == "2027-05-30T00:00:00Z"  # 2027-03-01 + 90d
    assert renewed["price_cents"] == 12_000


def test_cancelled_membership_is_final(ctx_factory: Ctx) -> None:
    member = start(ctx_factory)
    memberships.cancel_membership(ctx_factory("manager"), {"id": str(member["id"])})
    with pytest.raises(ConflictError, match="cannot be renewed"):
        memberships.renew(ctx_factory("manager"), {"id": str(member["id"])})
    checked = memberships.check(
        ctx_factory("operator"), {"id": str(member["id"]), "at": "2027-01-10T00:00:00Z"}
    )
    assert checked["state"] == "cancelled" and checked["entry_allowed"] is False


def test_plans_listing_exact(ctx_factory: Ctx) -> None:
    rows = {row["plan"]: row for row in memberships.plans(ctx_factory("viewer"), {})}
    assert rows["family_annual"]["price_cents"] == 69_000
    assert rows["annual"]["loyal_renewal_cents"] == 35_100
    assert rows["monthly"]["days"] == 30
