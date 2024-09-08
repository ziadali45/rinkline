"""Corporate accounts: credit ceiling, part-payment, ageing."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import corporate_accounts
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def account(ctx: Ctx, limit: str = "100000") -> Record:
    return corporate_accounts.add_account(
        ctx("manager"),
        {
            "company_name": "Acme Logistics",
            "contact_email": "ap@acme.example",
            "credit_limit_cents": limit,
            "terms_days": "30",
        },
    )


def invoice(ctx: Ctx, entry: Record, amount: str, issued: str = "2027-01-01T09:00:00Z") -> Record:
    return corporate_accounts.invoice(
        ctx("manager"),
        {
            "account_id": str(entry["id"]),
            "issued_at": issued,
            "amount_cents": amount,
            "description": "Team building ice time",
        },
    )


def pay(ctx: Ctx, entry: Record, amount: str) -> Record:
    return corporate_accounts.pay(
        ctx("operator"),
        {
            "invoice_id": str(entry["id"]),
            "paid_at": "2027-01-15T10:00:00Z",
            "amount_cents": amount,
            "method": "transfer",
            "reference": "PAY-1",
        },
    )


def test_ageing_bucket_boundaries() -> None:
    assert corporate_accounts.ageing_bucket(0) == "current"
    assert corporate_accounts.ageing_bucket(30) == "1_30"
    assert corporate_accounts.ageing_bucket(31) == "31_60"
    assert corporate_accounts.ageing_bucket(90) == "61_90"
    assert corporate_accounts.ageing_bucket(91) == "over_90"


def test_due_date_and_credit_ceiling(ctx_factory: Ctx) -> None:
    entry = account(ctx_factory)
    first = invoice(ctx_factory, entry, "60000")
    assert first["due_at"] == "2027-01-31T09:00:00Z"
    with pytest.raises(ValidationError, match="past the 100000 credit limit"):
        invoice(ctx_factory, entry, "40001")
    invoice(ctx_factory, entry, "40000")
    position = corporate_accounts.account_position(
        ctx_factory("manager"), {"account_id": str(entry["id"]), "at": "2027-01-10T00:00:00Z"}
    )
    assert position["outstanding_cents"] == 100_000
    assert position["headroom_cents"] == 0


def test_part_payments_settle_exactly(ctx_factory: Ctx) -> None:
    entry = account(ctx_factory)
    bill = invoice(ctx_factory, entry, "50000")
    part = pay(ctx_factory, bill, "20000")
    assert part["invoice_status"] == "part_paid"
    assert part["invoice_balance_cents"] == 30_000
    part_again = pay(ctx_factory, bill, "10000")
    assert part_again["invoice_status"] == "part_paid"
    with pytest.raises(ValidationError, match="exceeds the 20000"):
        pay(ctx_factory, bill, "20001")
    settled = pay(ctx_factory, bill, "20000")
    assert settled["invoice_status"] == "paid"
    assert settled["invoice_balance_cents"] == 0


def test_ageing_report(ctx_factory: Ctx) -> None:
    entry = account(ctx_factory, limit="500000")
    invoice(ctx_factory, entry, "10000", issued="2027-01-01T09:00:00Z")
    invoice(ctx_factory, entry, "20000", issued="2026-10-01T09:00:00Z")
    invoice(ctx_factory, entry, "30000", issued="2027-02-20T09:00:00Z")
    report = corporate_accounts.ageing(ctx_factory("manager"), {"at": "2027-03-01T09:00:00Z"})
    buckets = report["buckets"]
    # Due 31 Jan: 29 days past. Due 31 Oct: over 90. Due 22 Mar: current.
    assert buckets["1_30"] == {"invoices": 1, "balance_cents": 10_000}
    assert buckets["over_90"] == {"invoices": 1, "balance_cents": 20_000}
    assert buckets["current"] == {"invoices": 1, "balance_cents": 30_000}


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry = account(ctx_factory)
    bill = invoice(ctx_factory, entry, "50000")
    pay(ctx_factory, bill, "50000")
    report = corporate_accounts.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert report["invoiced_cents"] == 50_000
    assert report["collected_cents"] == 50_000
    assert report["total_outstanding_cents"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "corporate invoice")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "corporate pay")
