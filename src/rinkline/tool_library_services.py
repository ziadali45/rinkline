"""Service layer for the tool library: transactional domain logic.

Constants, pure rules, validators, and specs live in
``tool_library_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import format_ts, overlaps, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.tool_library_domain import DEPOSIT_BASIS_POINTS as DEPOSIT_BASIS_POINTS
from rinkline.tool_library_domain import LOAN_DAYS as LOAN_DAYS
from rinkline.tool_library_domain import LOAN_SPEC as LOAN_SPEC
from rinkline.tool_library_domain import LOAN_STATUSES as LOAN_STATUSES
from rinkline.tool_library_domain import MAINTENANCE_KINDS as MAINTENANCE_KINDS
from rinkline.tool_library_domain import MAINTENANCE_SPEC as MAINTENANCE_SPEC
from rinkline.tool_library_domain import MAX_CARRY_GRAMS as MAX_CARRY_GRAMS
from rinkline.tool_library_domain import MAX_CONCURRENT_LOANS as MAX_CONCURRENT_LOANS
from rinkline.tool_library_domain import MAX_RENEWALS as MAX_RENEWALS
from rinkline.tool_library_domain import MEMBER_SPEC as MEMBER_SPEC
from rinkline.tool_library_domain import MEMBER_STATUSES as MEMBER_STATUSES
from rinkline.tool_library_domain import MIN_DEPOSIT_CENTS as MIN_DEPOSIT_CENTS
from rinkline.tool_library_domain import PAYMENT_METHODS as PAYMENT_METHODS
from rinkline.tool_library_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.tool_library_domain import RESERVATION_SPEC as RESERVATION_SPEC
from rinkline.tool_library_domain import RESERVATION_STATUSES as RESERVATION_STATUSES
from rinkline.tool_library_domain import SPECS as SPECS
from rinkline.tool_library_domain import TOOL_CATEGORIES as TOOL_CATEGORIES
from rinkline.tool_library_domain import TOOL_SPEC as TOOL_SPEC
from rinkline.tool_library_domain import TOOL_STATUSES as TOOL_STATUSES
from rinkline.tool_library_domain import _member as _member
from rinkline.tool_library_domain import _tool as _tool
from rinkline.tool_library_domain import deposit_cents as deposit_cents
from rinkline.tool_library_domain import due_at as due_at
from rinkline.tool_library_domain import grams_from_kg as grams_from_kg
from rinkline.tool_library_domain import late_days as late_days
from rinkline.tool_library_domain import loan_days as loan_days
from rinkline.tool_library_domain import overdue_fine_cents as overdue_fine_cents
from rinkline.tool_library_domain import renewed_due_at as renewed_due_at


def borrow_tool(store: Store, tool_id: int, member_id: int, borrowed_at: str) -> Record:
    """Borrow a tool; due date and deposit derive from the tool."""
    tool = _tool(store, tool_id)
    with store.transaction():
        row = store.add(
            "tool_loans",
            tool_id=tool_id,
            member_id=member_id,
            borrowed_at=borrowed_at,
            due_at=due_at(str(tool["category"]), borrowed_at),
            deposit_cents=deposit_cents(int(tool["replacement_cents"])),
        )
        store.transition("library_tools", tool_id, "on_loan")
        held = store.list(
            "tool_reservations",
            where={"tool_id": tool_id, "member_id": member_id, "status": "held"},
        )
        for reservation in held:
            if (
                parse_ts(str(reservation["starts_at"]))
                <= parse_ts(borrowed_at)
                <= parse_ts(str(reservation["ends_at"]))
            ):
                store.transition("tool_reservations", int(reservation["id"]), "fulfilled")
    row["tool_code"] = tool["code"]
    return row


def return_tool(store: Store, loan_id: int, returned_at: str, damaged: bool) -> Record:
    """Return a tool; the overdue fine is computed in the same write."""
    loan = store.get_in("tool_loans", loan_id, ("on_loan",), "tool loan")
    tool = _tool(store, int(loan["tool_id"]))
    days = late_days(str(loan["due_at"]), returned_at)
    fine = overdue_fine_cents(days, int(tool["daily_fine_cents"]), int(tool["replacement_cents"]))
    with store.transaction():
        row = store.transition(
            "tool_loans",
            loan_id,
            "returned",
            {"returned_at": returned_at, "fine_cents": fine},
        )
        store.transition(
            "library_tools",
            int(tool["id"]),
            "maintenance" if damaged else "available",
        )
    row["days_late"] = days
    row["deposit_back_cents"] = int(loan["deposit_cents"]) - fine
    return row


def renew_loan(store: Store, loan_id: int, at: str) -> Record:
    """Renew a loan once more, unless overdue or reserved by another."""
    loan = store.get_in("tool_loans", loan_id, ("on_loan",), "tool loan")
    tool = _tool(store, int(loan["tool_id"]))
    if int(loan["renewals"]) >= MAX_RENEWALS:
        raise ConflictError(f"loan already renewed {MAX_RENEWALS} times")
    if parse_ts(at, "at") > parse_ts(str(loan["due_at"])):
        raise ConflictError("an overdue loan cannot renew; return the tool")
    new_due = renewed_due_at(str(tool["category"]), str(loan["due_at"]))
    held = store.list("tool_reservations", where={"tool_id": tool["id"], "status": "held"})
    for reservation in held:
        if int(reservation["member_id"]) == int(loan["member_id"]):
            continue
        if overlaps(
            parse_ts(str(loan["due_at"])),
            parse_ts(new_due),
            parse_ts(str(reservation["starts_at"])),
            parse_ts(str(reservation["ends_at"])),
        ):
            raise ConflictError("another member reserves the tool inside the renewal")
    row = store.patch("tool_loans", loan_id, due_at=new_due, renewals=int(loan["renewals"]) + 1)
    row["tool_code"] = tool["code"]
    return row


def reserve_tool(
    store: Store, tool_id: int, member_id: int, starts_at: str, ends_at: str
) -> Record:
    """Reserve a tool for a stated window, clashes refused live."""
    row = store.add(
        "tool_reservations",
        tool_id=tool_id,
        member_id=member_id,
        starts_at=starts_at,
        ends_at=ends_at,
    )
    row["tool_code"] = _tool(store, tool_id)["code"]
    return row


def pay_fine(
    store: Store, loan_id: int, paid_at: str, amount_cents: int, method: str, taken_by: str
) -> Record:
    """Pay part of a fine; the loan's paid total moves with it."""
    loan = store.get("tool_loans", loan_id)
    with store.transaction():
        row = store.add(
            "tool_payments",
            loan_id=loan_id,
            paid_at=paid_at,
            amount_cents=amount_cents,
            method=method,
            taken_by=taken_by,
        )
        paid = int(loan["paid_cents"]) + amount_cents
        store.patch("tool_loans", loan_id, paid_cents=paid)
    row["outstanding_cents"] = int(loan["fine_cents"]) - paid
    return row


def record_maintenance(
    store: Store,
    tool_id: int,
    serviced_at: str,
    kind: str,
    cost_cents: int,
    passed: bool,
    serviced_by: str,
) -> Record:
    """Service a tool; a pass restores it, a failure sidelines it."""
    tool = _tool(store, tool_id)
    with store.transaction():
        row = store.add(
            "tool_maintenance",
            tool_id=tool_id,
            serviced_at=serviced_at,
            kind=kind,
            cost_cents=cost_cents,
            passed=1 if passed else 0,
            serviced_by=serviced_by,
        )
        if passed and tool["status"] == "maintenance":
            store.transition("library_tools", tool_id, "available")
        elif not passed and tool["status"] == "available":
            store.transition("library_tools", tool_id, "maintenance")
    row["tool_status"] = store.get("library_tools", tool_id)["status"]
    return row


def overdue_loans(store: Store, at: datetime) -> list[Record]:
    """Loans past due at an explicit date, fines stated, in SQL order."""
    rows = store.list_compared(
        "tool_loans", "due_at", "<", format_ts(at), where={"status": "on_loan"}, order="due_at"
    )
    for row in rows:
        tool = _tool(store, int(row["tool_id"]))
        member = _member(store, int(row["member_id"]))
        days = late_days(str(row["due_at"]), format_ts(at))
        row["tool_code"] = tool["code"]
        row["member_email"] = member["email"]
        row["days_late"] = days
        row["fine_cents"] = overdue_fine_cents(
            days, int(tool["daily_fine_cents"]), int(tool["replacement_cents"])
        )
    return rows


def member_position(store: Store, member_id: int) -> Record:
    """Loans, deposits held, fines, and reservations for one member."""
    member = _member(store, member_id)
    loans = store.list("tool_loans", where={"member_id": member_id})
    live = [row for row in loans if row["status"] == "on_loan"]
    return {
        "member_id": member_id,
        "name": member["name"],
        "status": member["status"],
        "deposit_balance_cents": member["deposit_balance_cents"],
        "deposits_held_cents": sum(int(row["deposit_cents"]) for row in live),
        "loans_on_loan": len(live),
        "loans_returned": len([row for row in loans if row["status"] == "returned"]),
        "fines_cents": sum(int(row["fine_cents"]) for row in loans),
        "fines_paid_cents": sum(int(row["paid_cents"]) for row in loans),
        "reservations_held": store.count(
            "tool_reservations", {"member_id": member_id, "status": "held"}
        ),
    }


def tool_library_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loans, fines, payments, and maintenance over a window."""
    window = store.window(start, end)
    loans = window.rows("tool_loans", "borrowed_at")
    return {
        "loans": len(loans),
        "tools_by_status": store.group_counts("library_tools", "status", choices=TOOL_STATUSES),
        "members_active": store.count("tool_members", {"status": "active"}),
        "deposits_held_cents": store.sum_field(
            "tool_loans", "deposit_cents", {"status": "on_loan"}
        ),
        "fines_cents": sum(int(row["fine_cents"]) for row in loans),
        "payments_cents": window.total(
            "tool_payments", "amount_cents", "paid_at", status="recorded"
        ),
        "maintenance_cost_cents": window.total(
            "tool_maintenance", "cost_cents", "serviced_at", status="recorded"
        ),
        "maintenance_failures": window.count(
            "tool_maintenance", "serviced_at", status="recorded", passed=0
        ),
        "reservations_held": store.count("tool_reservations", {"status": "held"}),
    }


def quote_loan(
    replacement_cents: int, category: str, borrowed_at: str, daily_fine_cents: int
) -> Record:
    """Deposit, due date, and fine cap for a tool shape (viewer-safe)."""
    if daily_fine_cents < 0:
        raise ValidationError("daily_fine_cents must not be negative")
    return {
        "deposit_cents": deposit_cents(replacement_cents),
        "loan_days": loan_days(category),
        "due_at": due_at(category, borrowed_at),
        "fine_cap_cents": replacement_cents // 2,
        "daily_fine_cents": daily_fine_cents,
        "max_concurrent_loans": MAX_CONCURRENT_LOANS,
    }
