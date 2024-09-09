"""Ice contracts: exact pricing, sheet clashes, refund tiers."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ice_contracts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def contract(ctx: Ctx, sheet: Record, **overrides: str) -> Record:
    values = {
        "club_name": "Northgate Hockey Club",
        "contact_email": "ice@northgate.example",
        "sheet_id": str(sheet["id"]),
        "starts_at": "2027-01-01T00:00:00Z",
        "ends_at": "2027-04-01T00:00:00Z",
        "rate_cents_per_hour": "12000",
        "deposit_cents": "50000",
    }
    values.update(overrides)
    made = ice_contracts.add_contract(ctx("manager"), values)
    return ice_contracts.activate(ctx("manager"), {"id": str(made["id"])})


def book(ctx: Ctx, entry: Record, starts: str, ends: str) -> Record:
    return ice_contracts.book(
        ctx("operator"),
        {"contract_id": str(entry["id"]), "starts_at": starts, "ends_at": ends},
    )


def test_exact_price_or_refusal() -> None:
    assert ice_contracts.booking_price_cents(90, 12_000) == 18_000
    assert ice_contracts.booking_price_cents(45, 12_000) == 9_000
    with pytest.raises(ValidationError, match="not whole cents"):
        ice_contracts.booking_price_cents(7, 10_000)
    with pytest.raises(ValidationError, match="1-720 minutes"):
        ice_contracts.booking_price_cents(721, 12_000)


def test_refund_tiers_by_notice() -> None:
    start = "2027-02-15T18:00:00Z"
    assert ice_contracts.refund_cents(18_000, start, "2027-02-08T18:00:00Z") == 18_000
    assert ice_contracts.refund_cents(18_000, start, "2027-02-12T18:00:00Z") == 13_500
    assert ice_contracts.refund_cents(18_000, start, "2027-02-14T18:00:00Z") == 9_000
    assert ice_contracts.refund_cents(18_000, start, "2027-02-15T06:00:00Z") == 0


def test_booking_clash_and_window(ctx_factory: Ctx, sheet: Record) -> None:
    entry = contract(ctx_factory, sheet)
    first = book(ctx_factory, entry, "2027-02-01T18:00:00Z", "2027-02-01T19:30:00Z")
    assert first["minutes"] == 90
    assert first["price_cents"] == 18_000
    back_to_back = book(ctx_factory, entry, "2027-02-01T19:30:00Z", "2027-02-01T20:30:00Z")
    assert back_to_back["price_cents"] == 12_000
    with pytest.raises(ConflictError, match="already booked"):
        book(ctx_factory, entry, "2027-02-01T19:00:00Z", "2027-02-01T20:00:00Z")
    with pytest.raises(ValidationError, match="outside the contract window"):
        book(ctx_factory, entry, "2027-05-01T18:00:00Z", "2027-05-01T19:00:00Z")


def test_cancel_refund_and_balance(ctx_factory: Ctx, sheet: Record) -> None:
    entry = contract(ctx_factory, sheet)
    kept = book(ctx_factory, entry, "2027-02-01T18:00:00Z", "2027-02-01T19:00:00Z")
    dropped = book(ctx_factory, entry, "2027-02-08T18:00:00Z", "2027-02-08T19:30:00Z")
    cancelled = ice_contracts.cancel_booking(
        ctx_factory("manager"), {"id": str(dropped["id"]), "at": "2027-02-05T18:00:00Z"}
    )
    assert cancelled["refund_cents"] == 13_500
    report = ice_contracts.balance(ctx_factory("manager"), {"contract_id": str(entry["id"])})
    # 12,000 kept + 18,000 charged - 13,500 refunded = 16,500 owed.
    assert report["balance_cents"] == 16_500
    assert report["booked_minutes"] == 60
    with pytest.raises(ValidationError, match="exceeds the 16500"):
        ice_contracts.pay(
            ctx_factory("operator"),
            {
                "contract_id": str(entry["id"]),
                "paid_at": "2027-02-02T10:00:00Z",
                "amount_cents": "16501",
                "method": "transfer",
                "reference": "INV-1",
            },
        )
    ice_contracts.pay(
        ctx_factory("operator"),
        {
            "contract_id": str(entry["id"]),
            "paid_at": "2027-02-02T10:00:00Z",
            "amount_cents": "16500",
            "method": "transfer",
            "reference": "INV-1",
        },
    )
    settled = ice_contracts.balance(ctx_factory("manager"), {"contract_id": str(entry["id"])})
    assert settled["balance_cents"] == 0
    used = ice_contracts.mark_outcome(
        ctx_factory("operator"), {"id": str(kept["id"]), "outcome": "used"}
    )
    assert used["status"] == "used"


def test_summary_quote_and_permissions(ctx_factory: Ctx, sheet: Record) -> None:
    entry = contract(ctx_factory, sheet)
    book(ctx_factory, entry, "2027-02-01T18:00:00Z", "2027-02-01T19:00:00Z")
    report = ice_contracts.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["minutes_sold"] == 60
    assert report["charges_cents"] == 12_000
    assert report["active_contracts"] == 1
    quoted = ice_contracts.quote(
        ctx_factory("viewer"), {"minutes": "30", "rate_cents_per_hour": "12000"}
    )
    assert quoted["price_cents"] == 6_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "ice-contracts cancel-booking")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "ice-contracts book")
