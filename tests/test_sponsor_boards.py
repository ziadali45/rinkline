"""Sponsor boards: pro-rata pricing, overlap walls, renewal, refunds."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import sponsor_boards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def book(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "board_number": "7",
        "sponsor_name": "Acme Skates",
        "contact_email": "ads@acme.example",
        "position": "centre",
        "starts_at": "2027-01-01T00:00:00Z",
        "ends_at": "2027-03-02T00:00:00Z",
    }
    args.update(overrides)
    return sponsor_boards.book(ctx("manager"), args)


def test_contract_pricing_pro_rata() -> None:
    monthly, total, days = sponsor_boards.contract_total_cents(
        "centre", "2027-01-01T00:00:00Z", "2027-03-02T00:00:00Z"
    )
    assert (monthly, days, total) == (45_000, 60, 90_000)
    _monthly, total, days = sponsor_boards.contract_total_cents(
        "ends", "2027-01-01T00:00:00Z", "2027-02-15T00:00:00Z"
    )
    assert (days, total) == (45, 37_500)
    with pytest.raises(ValidationError, match="30-730 days"):
        sponsor_boards.contract_total_cents("ends", "2027-01-01T00:00:00Z", "2027-01-20T00:00:00Z")


def test_overlap_wall_and_back_to_back(ctx_factory: Ctx) -> None:
    first = book(ctx_factory)
    assert first["total_cents"] == 90_000
    with pytest.raises(ConflictError, match="already carries"):
        book(
            ctx_factory,
            sponsor_name="Rival",
            starts_at="2027-02-01T00:00:00Z",
            ends_at="2027-04-01T00:00:00Z",
        )
    neighbour = book(ctx_factory, board_number="8", sponsor_name="Neighbour")
    assert neighbour["board_number"] == 8
    renewed = sponsor_boards.renew(ctx_factory("manager"), {"id": str(first["id"]), "days": "30"})
    assert renewed["starts_at"] == "2027-03-02T00:00:00Z"
    assert renewed["ends_at"] == "2027-04-01T00:00:00Z"
    assert renewed["total_cents"] == 45_000
    assert renewed["renewed_from_id"] == first["id"]


def test_pay_activates_and_cancel_refunds(ctx_factory: Ctx) -> None:
    entry = book(ctx_factory)
    paid = sponsor_boards.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "90000", "at": "2027-01-05T00:00:00Z"},
    )
    assert paid["status"] == "active"
    assert paid["balance_cents"] == 0
    # Cancel halfway (30 of 60 days unused): 45000 less 10% fee.
    cancelled = sponsor_boards.cancel(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "cancelled_at": "2027-01-31T00:00:00Z"},
    )
    assert cancelled["refund_cents"] == 40_500
    assert cancelled["forfeited_cents"] == 49_500


def test_cancel_before_start_refunds_everything(ctx_factory: Ctx) -> None:
    entry = book(ctx_factory)
    sponsor_boards.pay(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "amount_cents": "45000", "at": "2026-12-20T00:00:00Z"},
    )
    cancelled = sponsor_boards.cancel(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "cancelled_at": "2026-12-25T00:00:00Z"},
    )
    assert cancelled["refund_cents"] == 45_000
    assert cancelled["forfeited_cents"] == 0


def test_occupancy_expiring_email_hiding(ctx_factory: Ctx) -> None:
    book(ctx_factory)
    book(ctx_factory, board_number="9", sponsor_name="Bakery", position="corner")
    occupancy = sponsor_boards.occupancy(ctx_factory("viewer"), {"at": "2027-01-15T00:00:00Z"})
    assert occupancy["occupied"] == 2
    assert occupancy["free"] == 22
    assert occupancy["sponsors_by_board"] == {"7": "Acme Skates", "9": "Bakery"}
    viewer_rows = sponsor_boards.list_ads(ctx_factory("viewer"), {})
    assert all("contact_email" not in row for row in viewer_rows)
    manager_rows = sponsor_boards.list_ads(ctx_factory("manager"), {})
    assert manager_rows[0]["contact_email"] == "ads@acme.example"
    expiring = sponsor_boards.expiring(
        ctx_factory("viewer"), {"at": "2027-02-15T00:00:00Z", "days": "30"}
    )
    assert len(expiring) == 2
    assert expiring[0]["days_left"] == 15
    summary = sponsor_boards.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["booked_cents"] == 90_000 + 60_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "boards book")
