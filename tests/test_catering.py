"""Catering slice: lead time, deposit, refund tiers, fulfilment."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import catering as concessions_ops
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def book(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "customer_name": "Acme Social Club",
        "contact_email": "social@acme.example",
        "event_at": "2027-02-10T18:00:00Z",
        "guests": "40",
        "package": "hot",
        "booked_at": "2027-02-01T09:00:00Z",
        "dietary_notes": "two vegetarian",
    }
    args.update(overrides)
    return concessions_ops.book_catering(ctx("operator"), args)


def test_quote_exact_cents(ctx_factory: Ctx) -> None:
    quote = concessions_ops.catering_quote(
        ctx_factory("viewer"), {"package": "deluxe", "guests": "25"}
    )
    assert quote["per_guest_cents"] == 2_200
    assert quote["total_cents"] == 55_000
    assert quote["deposit_cents"] == 16_500
    assert quote["balance_cents"] == 38_500
    assert concessions_ops.catering_quote_cents("snack", 11) == (8_800, 2_640)


def test_booking_computes_total_and_deposit(ctx_factory: Ctx) -> None:
    order = book(ctx_factory)
    assert order["total_cents"] == 56_000
    assert order["deposit_cents"] == 16_800
    assert order["paid_cents"] == 0
    assert order["status"] == "booked"


def test_lead_time_and_guest_bounds_refused(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="48 hours"):
        book(ctx_factory, booked_at="2027-02-09T09:00:00Z")
    with pytest.raises(ValidationError, match="guests must be >= 10"):
        book(ctx_factory, guests="9")
    with pytest.raises(ValidationError, match="unknown catering package"):
        concessions_ops.catering_quote_cents("banquet", 40)


def test_payment_confirms_at_deposit_and_caps_at_total(ctx_factory: Ctx) -> None:
    order = book(ctx_factory)
    part = concessions_ops.pay_catering(
        ctx_factory("operator"),
        {"id": str(order["id"]), "amount_cents": "10000", "at": "2027-02-02T09:00:00Z"},
    )
    assert part["status"] == "booked"
    assert part["balance_cents"] == 46_000
    confirmed = concessions_ops.pay_catering(
        ctx_factory("operator"),
        {"id": str(order["id"]), "amount_cents": "6800", "at": "2027-02-03T09:00:00Z"},
    )
    assert confirmed["status"] == "confirmed"
    assert confirmed["paid_cents"] == 16_800
    with pytest.raises(ValidationError, match="over the 56000 total"):
        concessions_ops.pay_catering(
            ctx_factory("operator"),
            {"id": str(order["id"]), "amount_cents": "40000", "at": "2027-02-04T09:00:00Z"},
        )


def test_cancel_refund_tiers(ctx_factory: Ctx) -> None:
    assert (
        concessions_ops.catering_refund_cents(
            10_001, "2027-02-10T18:00:00Z", "2027-02-01T18:00:00Z"
        )
        == 10_001
    )
    assert (
        concessions_ops.catering_refund_cents(
            10_001, "2027-02-10T18:00:00Z", "2027-02-05T18:00:00Z"
        )
        == 5_000
    )
    assert (
        concessions_ops.catering_refund_cents(
            10_001, "2027-02-10T18:00:00Z", "2027-02-09T18:00:00Z"
        )
        == 0
    )
    order = book(ctx_factory)
    concessions_ops.pay_catering(
        ctx_factory("operator"),
        {"id": str(order["id"]), "amount_cents": "16800", "at": "2027-02-02T09:00:00Z"},
    )
    cancelled = concessions_ops.cancel_catering(
        ctx_factory("manager"),
        {"id": str(order["id"]), "cancelled_at": "2027-02-05T18:00:00Z"},
    )
    assert cancelled["refund_cents"] == 8_400
    assert cancelled["forfeited_cents"] == 8_400
    assert cancelled["status"] == "cancelled"


def test_fulfil_needs_event_and_settled_bill(ctx_factory: Ctx) -> None:
    order = book(ctx_factory)
    concessions_ops.pay_catering(
        ctx_factory("operator"),
        {"id": str(order["id"]), "amount_cents": "16800", "at": "2027-02-02T09:00:00Z"},
    )
    with pytest.raises(ConflictError, match="not yet reached"):
        concessions_ops.fulfil_catering(
            ctx_factory("operator"), {"id": str(order["id"]), "at": "2027-02-10T17:00:00Z"}
        )
    with pytest.raises(ConflictError, match="still owes 39200"):
        concessions_ops.fulfil_catering(
            ctx_factory("operator"), {"id": str(order["id"]), "at": "2027-02-10T19:00:00Z"}
        )
    concessions_ops.pay_catering(
        ctx_factory("operator"),
        {"id": str(order["id"]), "amount_cents": "39200", "at": "2027-02-10T19:05:00Z"},
    )
    done = concessions_ops.fulfil_catering(
        ctx_factory("operator"), {"id": str(order["id"]), "at": "2027-02-10T20:00:00Z"}
    )
    assert done["status"] == "fulfilled"


def test_summary_and_sensitive_reads(ctx_factory: Ctx) -> None:
    book(ctx_factory)
    book(ctx_factory, package="snack", guests="10", event_at="2027-02-12T18:00:00Z")
    summary = concessions_ops.catering_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["orders"] == 2
    assert summary["booked_total_cents"] == 64_000
    assert summary["by_package"]["hot"]["guests"] == 40
    assert summary["outstanding_cents"] == 64_000
    assert not Actor(id=1, name="vic", role="viewer").can("catering list")
    assert Actor(id=2, name="mia", role="manager").can("catering list")
    assert Actor(id=1, name="vic", role="viewer").can("catering quote")
