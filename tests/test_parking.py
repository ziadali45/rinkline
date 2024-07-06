"""Parking: grace, caps, EV overstay, permit tiers and coverage."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import parking
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def permit(ctx: Ctx, plate: str = "ab-123", zone: str = "standard") -> Record:
    return parking.add_permit(
        ctx("operator"),
        {
            "plate": plate,
            "holder_name": "Sam Skater",
            "holder_email": "sam@example.org",
            "zone": zone,
            "starts_at": "2027-01-01T00:00:00Z",
            "ends_at": "2027-01-31T00:00:00Z",
        },
    )


def test_stay_charge_grace_started_hours_and_cap() -> None:
    grace = parking.stay_charge_cents("standard", "2027-01-10T08:00:00Z", "2027-01-10T08:15:00Z")
    assert grace["charge_cents"] == 0
    assert grace["started_hours"] == 0
    # 76 minutes: 61 billable after grace, so two started hours.
    two = parking.stay_charge_cents("standard", "2027-01-10T08:00:00Z", "2027-01-10T09:16:00Z")
    assert two["started_hours"] == 2
    assert two["charge_cents"] == 300
    # A full day bills the ten-hour cap, not 24 hours.
    day = parking.stay_charge_cents("premium", "2027-01-10T00:00:00Z", "2027-01-11T00:00:00Z")
    assert day["billed_hours"] == 10
    assert day["charge_cents"] == 3_000
    with pytest.raises(ValidationError, match="must end after"):
        parking.stay_charge_cents("standard", "2027-01-10T09:00:00Z", "2027-01-10T08:00:00Z")
    with pytest.raises(ValidationError, match="zone must be one of"):
        parking.stay_charge_cents("roof", "2027-01-10T08:00:00Z", "2027-01-10T09:00:00Z")


def test_ev_overstay_flat_charge_past_four_hours() -> None:
    under = parking.stay_charge_cents("ev", "2027-01-10T08:00:00Z", "2027-01-10T12:00:00Z")
    assert under["overstay_cents"] == 0
    assert under["charge_cents"] == 800  # 4 started hours at 200, grace inside
    over = parking.stay_charge_cents("ev", "2027-01-10T08:00:00Z", "2027-01-10T12:01:00Z")
    assert over["overstay_cents"] == 1_000
    assert over["charge_cents"] == 800 + 1_000
    accessible = parking.stay_charge_cents(
        "accessible", "2027-01-10T08:00:00Z", "2027-01-10T10:00:00Z"
    )
    assert accessible["charge_cents"] == 100


def test_permit_price_tiers_exact() -> None:
    week = parking.permit_price_cents("standard", "2027-01-01T00:00:00Z", "2027-01-08T00:00:00Z")
    assert week["days"] == 7
    assert week["daily_cents"] == 1_200
    assert week["discount_pct"] == 0
    assert week["price_cents"] == 8_400
    month = parking.permit_price_cents("standard", "2027-01-01T00:00:00Z", "2027-01-31T00:00:00Z")
    assert month["discount_pct"] == 20
    assert month["price_cents"] == round(1_200 * 30 * 0.8)
    quarter = parking.permit_price_cents("ev", "2027-01-01T00:00:00Z", "2027-04-01T00:00:00Z")
    assert quarter["days"] == 90
    assert quarter["discount_pct"] == 35
    assert quarter["price_cents"] == round(1_600 * 90 * 0.65)
    with pytest.raises(ValidationError, match="at most 366 days"):
        parking.permit_price_cents("standard", "2027-01-01T00:00:00Z", "2028-02-01T00:00:00Z")


def test_plate_normalisation_and_shape() -> None:
    assert parking.normalise_plate(" ab 123 ") == "AB123"
    assert parking.normalise_plate("xy-9") == "XY-9"
    with pytest.raises(ValidationError, match="invalid shape"):
        parking.normalise_plate("!")
    with pytest.raises(ValidationError, match="invalid shape"):
        parking.normalise_plate("toolongplate123")


def test_permit_lifecycle_payment_and_overlap(ctx_factory: Ctx) -> None:
    made = permit(ctx_factory)
    assert made["plate"] == "AB-123"
    assert made["price_cents"] == 28_800
    assert made["balance_cents"] == 28_800
    with pytest.raises(ConflictError, match="already holds active permit"):
        permit(ctx_factory)
    paid = parking.pay_permit(
        ctx_factory("operator"),
        {"id": str(made["id"]), "amount_cents": "28800", "at": "2027-01-01T09:00:00Z"},
    )
    assert paid["balance_cents"] == 0
    with pytest.raises(ValidationError, match="over the 28800 price"):
        parking.pay_permit(
            ctx_factory("operator"),
            {"id": str(made["id"]), "amount_cents": "1", "at": "2027-01-01T10:00:00Z"},
        )
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "parking permits")
    require_permission(ctx_factory("viewer").actor, "parking occupancy")


def test_permit_cancel_refunds_unused_share(ctx_factory: Ctx) -> None:
    made = permit(ctx_factory)
    parking.pay_permit(
        ctx_factory("operator"),
        {"id": str(made["id"]), "amount_cents": "28800", "at": "2027-01-01T09:00:00Z"},
    )
    # Half the 30 days unused at the midpoint: half the paid money back.
    done = parking.cancel_permit(
        ctx_factory("manager"), {"id": str(made["id"]), "at": "2027-01-16T00:00:00Z"}
    )
    assert done["status"] == "cancelled"
    assert done["refund_cents"] == 14_400


def test_stay_entry_exit_and_permit_coverage(ctx_factory: Ctx) -> None:
    made = permit(ctx_factory)
    stay = parking.enter(
        ctx_factory("operator"),
        {"plate": "AB-123", "zone": "standard", "entered_at": "2027-01-10T08:00:00Z"},
    )
    with pytest.raises(ConflictError, match="already parked"):
        parking.enter(
            ctx_factory("operator"),
            {"plate": "ab-123", "zone": "premium", "entered_at": "2027-01-10T08:30:00Z"},
        )
    # Permit not paid up yet: the hourly charge applies.
    out = parking.exit_stay(
        ctx_factory("operator"), {"id": str(stay["id"]), "exited_at": "2027-01-10T10:00:00Z"}
    )
    assert out["charge_cents"] == 300
    assert out["covered_by_permit"] is None
    parking.pay_permit(
        ctx_factory("operator"),
        {"id": str(made["id"]), "amount_cents": "28800", "at": "2027-01-10T11:00:00Z"},
    )
    again = parking.enter(
        ctx_factory("operator"),
        {"plate": "AB-123", "zone": "standard", "entered_at": "2027-01-11T08:00:00Z"},
    )
    covered = parking.exit_stay(
        ctx_factory("operator"), {"id": str(again["id"]), "exited_at": "2027-01-11T12:00:00Z"}
    )
    assert covered["charge_cents"] == 0
    assert covered["covered_by_permit"] == made["id"]


def test_permit_expiring_mid_stay_does_not_cover(ctx_factory: Ctx) -> None:
    made = permit(ctx_factory)
    parking.pay_permit(
        ctx_factory("operator"),
        {"id": str(made["id"]), "amount_cents": "28800", "at": "2027-01-01T09:00:00Z"},
    )
    stay = parking.enter(
        ctx_factory("operator"),
        {"plate": "AB-123", "zone": "standard", "entered_at": "2027-01-30T22:00:00Z"},
    )
    out = parking.exit_stay(
        ctx_factory("operator"), {"id": str(stay["id"]), "exited_at": "2027-01-31T02:00:00Z"}
    )
    assert out["covered_by_permit"] is None
    assert out["charge_cents"] == 600


def test_occupancy_and_summary(ctx_factory: Ctx) -> None:
    permit(ctx_factory)
    parking.enter(
        ctx_factory("operator"),
        {"plate": "ZZ-1", "zone": "ev", "entered_at": "2027-01-10T08:00:00Z"},
    )
    occ = parking.occupancy(ctx_factory("viewer"), {})
    assert occ["parked_total"] == 1
    assert occ["zones"]["ev"] == {
        "spaces": 24,
        "parked": 1,
        "free": 23,
        "occupancy_pct": 4.2,
    }
    summary = parking.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["stays_entered"] == 1
    assert summary["permits_started"] == 1
    assert summary["permit_price_cents"] == 28_800
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "parking summary")
