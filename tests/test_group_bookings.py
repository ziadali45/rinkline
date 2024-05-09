"""Group bookings: tier pricing, ice clashes, check-in, refunds."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import group_bookings, sessions
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def book(
    ctx: Ctx,
    sheet: Record,
    skaters: str = "30",
    starts_at: str = "2027-02-10T18:00:00Z",
    ends_at: str = "2027-02-10T20:00:00Z",
) -> Record:
    return group_bookings.book_group(
        ctx("operator"),
        {
            "organiser_name": "Acme Social Club",
            "contact_email": "social@acme.example",
            "sheet_id": str(sheet["id"]),
            "starts_at": starts_at,
            "ends_at": ends_at,
            "skaters": skaters,
        },
    )


def test_tier_pricing_exact(ctx_factory: Ctx) -> None:
    assert group_bookings.group_quote_cents(10) == (9_000, 2_250, 0)
    assert group_bookings.group_quote_cents(24) == (21_600, 5_400, 0)
    assert group_bookings.group_quote_cents(25) == (20_250, 5_063, 10)
    assert group_bookings.group_quote_cents(50) == (36_000, 9_000, 20)
    quote = group_bookings.group_quote(ctx_factory("viewer"), {"skaters": "30"})
    assert quote["price_cents"] == 24_300
    assert quote["deposit_cents"] == 6_075
    assert quote["discount_pct"] == 10
    with pytest.raises(ValidationError, match="skaters must be 10-200"):
        group_bookings.group_quote_cents(9)


def test_booking_computes_price_and_holds_ice(ctx_factory: Ctx, sheet: Record) -> None:
    booking = book(ctx_factory, sheet)
    assert booking["price_cents"] == 24_300
    assert booking["deposit_cents"] == 6_075
    assert booking["status"] == "booked"
    with pytest.raises(ConflictError, match="overlaps group booking"):
        book(ctx_factory, sheet, starts_at="2027-02-10T19:00:00Z", ends_at="2027-02-10T21:00:00Z")
    back_to_back = book(
        ctx_factory, sheet, starts_at="2027-02-10T20:00:00Z", ends_at="2027-02-10T22:00:00Z"
    )
    assert back_to_back["status"] == "booked"


def test_group_clashes_with_public_session(ctx_factory: Ctx, sheet: Record) -> None:
    sessions.add_session(
        ctx_factory("manager"),
        {
            "sheet_id": str(sheet["id"]),
            "title": "Public skate",
            "starts_at": "2027-02-10T18:00:00Z",
            "ends_at": "2027-02-10T20:00:00Z",
            "base_price_cents": "1200",
        },
    )
    with pytest.raises(ConflictError, match="overlaps session"):
        book(ctx_factory, sheet)


def test_capacity_ceiling_from_sheet_area(ctx_factory: Ctx, sheet: Record) -> None:
    # 60x30 m sheet: safe capacity 225, group cap 200 fits, so use
    # duration and skater bounds for the refusal paths here.
    with pytest.raises(ValidationError, match="must last 60-240"):
        book(ctx_factory, sheet, ends_at="2027-02-10T18:30:00Z")
    big = book(ctx_factory, sheet, skaters="200")
    assert big["price_cents"] == 144_000


def test_pay_confirm_check_in_and_complete(ctx_factory: Ctx, sheet: Record) -> None:
    booking = book(ctx_factory, sheet)
    paid = group_bookings.pay_group(
        ctx_factory("operator"),
        {"id": str(booking["id"]), "amount_cents": "6075", "at": "2027-02-01T09:00:00Z"},
    )
    assert paid["status"] == "confirmed"
    assert paid["balance_cents"] == 18_225
    with pytest.raises(ConflictError, match="check-in runs"):
        group_bookings.check_in_group(
            ctx_factory("operator"),
            {"id": str(booking["id"]), "count": "10", "at": "2027-02-10T17:00:00Z"},
        )
    checked = group_bookings.check_in_group(
        ctx_factory("operator"),
        {"id": str(booking["id"]), "count": "27", "at": "2027-02-10T17:45:00Z"},
    )
    assert checked["checked_in"] == 27
    assert checked["still_expected"] == 3
    with pytest.raises(ConflictError, match="would pass the 30 booked"):
        group_bookings.check_in_group(
            ctx_factory("operator"),
            {"id": str(booking["id"]), "count": "4", "at": "2027-02-10T18:05:00Z"},
        )
    group_bookings.pay_group(
        ctx_factory("operator"),
        {"id": str(booking["id"]), "amount_cents": "18225", "at": "2027-02-10T19:00:00Z"},
    )
    done = group_bookings.complete_group(
        ctx_factory("operator"), {"id": str(booking["id"]), "at": "2027-02-10T20:05:00Z"}
    )
    assert done["status"] == "completed"
    assert done["no_show_skaters"] == 3


def test_cancel_refund_tiers_and_summary(ctx_factory: Ctx, sheet: Record) -> None:
    assert (
        group_bookings.group_refund_cents(10_001, "2027-02-10T18:00:00Z", "2027-01-20T18:00:00Z")
        == 10_001
    )
    assert (
        group_bookings.group_refund_cents(10_001, "2027-02-10T18:00:00Z", "2027-02-01T18:00:00Z")
        == 5_000
    )
    assert (
        group_bookings.group_refund_cents(10_001, "2027-02-10T18:00:00Z", "2027-02-08T18:00:00Z")
        == 0
    )
    booking = book(ctx_factory, sheet)
    group_bookings.pay_group(
        ctx_factory("operator"),
        {"id": str(booking["id"]), "amount_cents": "6075", "at": "2027-02-01T09:00:00Z"},
    )
    cancelled = group_bookings.cancel_group(
        ctx_factory("manager"),
        {"id": str(booking["id"]), "cancelled_at": "2027-02-01T18:00:00Z"},
    )
    assert cancelled["refund_cents"] == 3_037
    summary = group_bookings.group_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["bookings"] == 1
    assert summary["by_status"] == {"cancelled": 1}
    assert summary["booked_total_cents"] == 0
    assert not Actor(id=1, name="ola", role="operator").can("groups list")
    assert Actor(id=2, name="mia", role="manager").can("groups summary")
    assert Actor(id=3, name="vic", role="viewer").can("groups quote")
