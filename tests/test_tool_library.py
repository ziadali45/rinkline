"""Tool library: deposits, carry limits, fines, renewals, reservations."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import tool_library as tl
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _tool(store: Store, code: str = "DRILL-1", weight: int = 2_500) -> Record:
    return store.create(
        "library_tools",
        {
            "code": code,
            "name": "Cordless drill",
            "category": "power",
            "replacement_cents": 12_000,
            "daily_fine_cents": 150,
            "weight_grams": weight,
        },
    )


def _member(store: Store, balance: int = 20_000, email: str = "mia@example.org") -> Record:
    return store.create(
        "tool_members",
        {
            "name": "Member Mia",
            "email": email,
            "joined_at": "2027-01-02T09:00:00Z",
            "deposit_balance_cents": balance,
        },
    )


def test_deposit_due_and_fine_exact() -> None:
    assert tl.deposit_cents(12_000) == 3_000
    assert tl.deposit_cents(1_000) == 500
    assert tl.due_at("power", "2027-01-10T09:00:00Z") == "2027-01-13T09:00:00Z"
    assert tl.late_days("2027-01-13T09:00:00Z", "2027-01-15T10:00:00Z") == 3
    assert tl.overdue_fine_cents(3, 150, 12_000) == 450
    assert tl.overdue_fine_cents(100, 150, 12_000) == 6_000
    assert tl.grams_from_kg(Decimal("2.5")) == 2_500
    quote = tl.quote_loan(12_000, "power", "2027-01-10T09:00:00Z", 150)
    assert quote["deposit_cents"] == 3_000
    assert quote["fine_cap_cents"] == 6_000


def test_borrow_return_and_fine_payment(store: Store) -> None:
    tool = _tool(store)
    member = _member(store)
    loan = tl.borrow_tool(store, int(tool["id"]), int(member["id"]), "2027-01-10T09:00:00Z")
    assert loan["due_at"] == "2027-01-13T09:00:00Z"
    assert store.get("library_tools", int(tool["id"]))["status"] == "on_loan"
    back = tl.return_tool(store, int(loan["id"]), "2027-01-15T10:00:00Z", False)
    assert back["fine_cents"] == 450
    assert back["days_late"] == 3
    assert back["deposit_back_cents"] == 2_550
    paid = tl.pay_fine(store, int(loan["id"]), "2027-01-15T11:00:00Z", 200, "card", "mgr-one")
    assert paid["outstanding_cents"] == 250
    with pytest.raises(ValidationError, match="outstanding fine"):
        tl.pay_fine(store, int(loan["id"]), "2027-01-15T12:00:00Z", 300, "card", "mgr-one")


def test_deposit_balance_and_carry_limit(store: Store) -> None:
    heavy = _tool(store, code="GEN-1", weight=19_000)
    drill = _tool(store)
    member = _member(store, balance=3_500)
    tl.borrow_tool(store, int(drill["id"]), int(member["id"]), "2027-01-10T09:00:00Z")
    press = _tool(store, code="PRESS-1", weight=1_000)
    with pytest.raises(ConflictError, match="deposit balance"):
        tl.borrow_tool(store, int(press["id"]), int(member["id"]), "2027-01-10T09:05:00Z")
    rich = _member(store, balance=50_000, email="rich@example.org")
    tl.borrow_tool(store, int(heavy["id"]), int(rich["id"]), "2027-01-10T09:10:00Z")
    saw = _tool(store, code="SAW-1", weight=2_000)
    with pytest.raises(ConflictError, match="carry"):
        tl.borrow_tool(store, int(saw["id"]), int(rich["id"]), "2027-01-10T09:15:00Z")


def test_renewal_rules_and_reservation_block(store: Store) -> None:
    tool = _tool(store)
    member = _member(store)
    other = _member(store, email="ola@example.org")
    loan = tl.borrow_tool(store, int(tool["id"]), int(member["id"]), "2027-01-10T09:00:00Z")
    renewed = tl.renew_loan(store, int(loan["id"]), "2027-01-12T09:00:00Z")
    assert renewed["due_at"] == "2027-01-16T09:00:00Z"
    assert renewed["renewals"] == 1
    tl.reserve_tool(
        store,
        int(tool["id"]),
        int(other["id"]),
        "2027-01-17T09:00:00Z",
        "2027-01-19T09:00:00Z",
    )
    with pytest.raises(ConflictError, match="reserves the tool"):
        tl.renew_loan(store, int(loan["id"]), "2027-01-15T09:00:00Z")


def test_reservation_clash_and_fulfilment(store: Store) -> None:
    tool = _tool(store)
    member = _member(store)
    other = _member(store, email="ola@example.org")
    held = tl.reserve_tool(
        store,
        int(tool["id"]),
        int(member["id"]),
        "2027-01-10T09:00:00Z",
        "2027-01-12T09:00:00Z",
    )
    with pytest.raises(ConflictError, match="reserved then"):
        tl.reserve_tool(
            store,
            int(tool["id"]),
            int(other["id"]),
            "2027-01-11T09:00:00Z",
            "2027-01-13T09:00:00Z",
        )
    tl.borrow_tool(store, int(tool["id"]), int(member["id"]), "2027-01-10T10:00:00Z")
    assert store.get("tool_reservations", int(held["id"]))["status"] == "fulfilled"


def test_maintenance_sidelines_and_restores(store: Store) -> None:
    tool = _tool(store)
    failed = tl.record_maintenance(
        store, int(tool["id"]), "2027-01-10T09:00:00Z", "safety_check", 0, False, "op-one"
    )
    assert failed["tool_status"] == "maintenance"
    member = _member(store)
    with pytest.raises(ConflictError, match="maintenance"):
        tl.borrow_tool(store, int(tool["id"]), int(member["id"]), "2027-01-10T10:00:00Z")
    fixed = tl.record_maintenance(
        store, int(tool["id"]), "2027-01-11T09:00:00Z", "repair", 2_500, True, "op-one"
    )
    assert fixed["tool_status"] == "available"


def test_overdue_position_and_summary(store: Store) -> None:
    tool = _tool(store)
    member = _member(store)
    tl.borrow_tool(store, int(tool["id"]), int(member["id"]), "2027-01-10T09:00:00Z")
    overdue = tl.overdue_loans(store, datetime(2027, 1, 16, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["days_late"] == 3
    assert overdue[0]["fine_cents"] == 450
    assert overdue[0]["member_email"] == "mia@example.org"
    position = tl.member_position(store, int(member["id"]))
    assert position["deposits_held_cents"] == 3_000
    assert position["loans_on_loan"] == 1
    summary = tl.tool_library_summary(store, JAN, FEB)
    assert summary["loans"] == 1
    assert summary["members_active"] == 1
    assert summary["deposits_held_cents"] == 3_000


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "toollibrary quote")
    require_permission(ctx_factory("operator").actor, "toollibrary tool-return")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "toollibrary members")
    require_permission(ctx_factory("manager").actor, "toollibrary overdue")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = tl.toollib_catalogue(ctx_factory("viewer"), {})
    assert catalogue["max_concurrent_loans"] == 5
    tool = tl.toollib_tool_add(
        manager,
        {
            "code": "LAD-1",
            "name": "Step ladder",
            "category": "ladder",
            "replacement_cents": "9000",
            "daily_fine_cents": "100",
            "weight_grams": "6000",
        },
    )
    member = tl.toollib_member_add(
        manager,
        {
            "name": "Member Mia",
            "email": "mia@example.org",
            "joined_at": "2027-01-02T09:00:00Z",
            "deposit_balance_cents": "10000",
        },
    )
    loan = tl.toollib_borrow(
        manager,
        {
            "tool_id": str(tool["id"]),
            "member_id": str(member["id"]),
            "borrowed_at": "2027-01-10T09:00:00Z",
        },
    )
    assert loan["deposit_cents"] == 2_250
    back = tl.toollib_return(
        ctx_factory("operator"),
        {"id": str(loan["id"]), "returned_at": "2027-01-12T09:00:00Z", "damaged": "false"},
    )
    assert back["fine_cents"] == 0
