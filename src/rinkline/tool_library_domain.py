"""Domain layer for the tool library: loans, deposits, validators, specs.

Split from ``tool_library_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``tool_library`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, overlaps, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

TOOL_CATEGORIES = ("power", "garden", "kitchen", "cleaning", "paint", "ladder")
TOOL_STATUSES = ("available", "on_loan", "maintenance", "retired")
MEMBER_STATUSES = ("active", "suspended", "closed")
LOAN_STATUSES = ("on_loan", "returned", "lost")
RESERVATION_STATUSES = ("held", "fulfilled", "cancelled", "expired")
MAINTENANCE_KINDS = ("sharpen", "repair", "clean", "calibrate", "safety_check")
PAYMENT_METHODS = ("card", "cash", "transfer")
MAX_CONCURRENT_LOANS = 5
MAX_CARRY_GRAMS = 20_000
MAX_RENEWALS = 2
DEPOSIT_BASIS_POINTS = 2_500
MIN_DEPOSIT_CENTS = 500
LOAN_DAYS = {"power": 3, "garden": 7, "kitchen": 7, "cleaning": 2, "paint": 5, "ladder": 3}


def loan_days(category: str) -> int:
    """Loan length in days for a tool category, unknown refused."""
    if category not in LOAN_DAYS:
        raise ValidationError(f"category must be one of {', '.join(TOOL_CATEGORIES)}: {category!r}")
    return LOAN_DAYS[category]


def deposit_cents(replacement_cents: int) -> int:
    """Deposit held for a tool: a quarter of replacement, floored."""
    if replacement_cents < 1:
        raise ValidationError("replacement_cents must be positive")
    return max(MIN_DEPOSIT_CENTS, replacement_cents * DEPOSIT_BASIS_POINTS // 10_000)


def due_at(category: str, borrowed_at: str) -> str:
    """When a loan falls due, exact days after borrowing."""
    return format_ts(parse_ts(borrowed_at, "borrowed_at") + timedelta(days=loan_days(category)))


def late_days(due: str, returned_at: str) -> int:
    """Whole late days between due and return, never negative."""
    delta = parse_ts(returned_at, "returned_at") - parse_ts(due, "due_at")
    return max(0, delta.days + (1 if delta.seconds else 0))


def overdue_fine_cents(days_late: int, daily_fine_cents: int, replacement_cents: int) -> int:
    """Overdue fine in exact cents, capped at half the replacement."""
    if days_late < 0 or daily_fine_cents < 0 or replacement_cents < 1:
        raise ValidationError("fine inputs must not be negative")
    return min(days_late * daily_fine_cents, replacement_cents // 2)


def renewed_due_at(category: str, current_due: str) -> str:
    """Due date after one renewal, exact category days later."""
    return format_ts(parse_ts(current_due, "due_at") + timedelta(days=loan_days(category)))


def _tool(store: Store, tool_id: int) -> Record:
    return store.get("library_tools", tool_id)


def _member(store: Store, member_id: int) -> Record:
    return store.get("tool_members", member_id)


def _check_loan(store: Store, values: Record) -> None:
    tool = _tool(store, int(values["tool_id"]))
    member = _member(store, int(values["member_id"]))
    expected_due = due_at(str(tool["category"]), str(values["borrowed_at"]))
    # A renewal moves due_at past the first computed date, so the
    # pin only bites before any renewal has been recorded.
    if int(values["renewals"]) == 0 and str(values["due_at"]) != expected_due:
        raise ValidationError(f"due_at must be the computed {expected_due}")
    if int(values["deposit_cents"]) != deposit_cents(int(tool["replacement_cents"])):
        raise ValidationError(
            f"deposit_cents must be the computed {deposit_cents(int(tool['replacement_cents']))}"
        )
    if int(values["paid_cents"]) > int(values["fine_cents"]):
        raise ValidationError("paid_cents must not pass the fine")
    if values.get("returned_at") and parse_ts(str(values["returned_at"])) < parse_ts(
        str(values["borrowed_at"])
    ):
        raise ValidationError("a tool returns after it is borrowed, not before")
    if not creating(values):
        return
    if tool["status"] != "available":
        raise ConflictError(f"tool {tool['code']!r} is {tool['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    live = store.list("tool_loans", where={"member_id": member["id"], "status": "on_loan"})
    if len(live) >= MAX_CONCURRENT_LOANS:
        raise ConflictError(f"member already holds {MAX_CONCURRENT_LOANS} tools")
    carried = int(tool["weight_grams"])
    held_deposit = int(values["deposit_cents"])
    for loan in live:
        other = _tool(store, int(loan["tool_id"]))
        carried += int(other["weight_grams"])
        held_deposit += int(loan["deposit_cents"])
    if carried > MAX_CARRY_GRAMS:
        raise ConflictError(f"member would carry {carried} grams; limit is {MAX_CARRY_GRAMS}")
    if held_deposit > int(member["deposit_balance_cents"]):
        raise ConflictError("member deposit balance does not cover the deposits held")


def _check_reservation(store: Store, values: Record) -> None:
    tool = _tool(store, int(values["tool_id"]))
    member = _member(store, int(values["member_id"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "tool reservation")
    if ends - starts > timedelta(days=7):
        raise ValidationError("a reservation holds at most seven days")
    if not creating(values):
        return
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if tool["status"] == "retired":
        raise ConflictError(f"tool {tool['code']!r} is retired")
    held = store.list("tool_reservations", where={"tool_id": tool["id"], "status": "held"})
    for row in held:
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"]))):
            raise ConflictError(f"tool is reserved then by reservation #{row['id']}")


def _check_payment(store: Store, values: Record) -> None:
    loan = store.get("tool_loans", int(values["loan_id"]))
    if int(values["amount_cents"]) < 1:
        raise ValidationError("amount_cents must be positive")
    if not creating(values):
        return
    outstanding = int(loan["fine_cents"]) - int(loan["paid_cents"])
    if int(values["amount_cents"]) > outstanding:
        raise ValidationError(f"amount_cents passes the outstanding fine {outstanding}")


TOOL_SPEC = spec(
    "library_tools",
    code=text(max_length=20),
    name=text(max_length=60),
    category=text(choices=TOOL_CATEGORIES),
    replacement_cents=money(),
    daily_fine_cents=money(),
    weight_grams=count(minimum=50, maximum=30_000),
    status=status("available", TOOL_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "maintenance", "retired"),
        "on_loan": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

MEMBER_SPEC = spec(
    "tool_members",
    name=text(),
    email=email("email"),
    joined_at=stamp(),
    deposit_balance_cents=money(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "closed"), "suspended": ("active", "closed")},
)

LOAN_SPEC = spec(
    "tool_loans",
    tool_id=ref(),
    member_id=ref(),
    borrowed_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    deposit_cents=money(),
    fine_cents=money(default=0),
    paid_cents=money(default=0),
    renewals=count(minimum=0, maximum=MAX_RENEWALS, default=0),
    status=status("on_loan", LOAN_STATUSES),
    transitions={"on_loan": ("returned", "lost")},
    validate=_check_loan,
)

RESERVATION_SPEC = spec(
    "tool_reservations",
    tool_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("held", RESERVATION_STATUSES),
    transitions={"held": ("fulfilled", "cancelled", "expired")},
    validate=_check_reservation,
)

PAYMENT_SPEC = recorded_spec(
    "tool_payments",
    loan_id=ref(),
    paid_at=stamp(),
    amount_cents=money(),
    method=text(choices=PAYMENT_METHODS),
    taken_by=text(),
    validate=_check_payment,
)

MAINTENANCE_SPEC = recorded_spec(
    "tool_maintenance",
    tool_id=ref(),
    serviced_at=stamp(),
    kind=text(choices=MAINTENANCE_KINDS),
    cost_cents=money(),
    passed=flag(),
    serviced_by=text(),
)

SPECS = specs_of(
    TOOL_SPEC, MEMBER_SPEC, LOAN_SPEC, RESERVATION_SPEC, PAYMENT_SPEC, MAINTENANCE_SPEC
)

__all__ = (
    "DEPOSIT_BASIS_POINTS",
    "LOAN_DAYS",
    "LOAN_SPEC",
    "LOAN_STATUSES",
    "MAINTENANCE_KINDS",
    "MAINTENANCE_SPEC",
    "MAX_CARRY_GRAMS",
    "MAX_CONCURRENT_LOANS",
    "MAX_RENEWALS",
    "MEMBER_SPEC",
    "MEMBER_STATUSES",
    "MIN_DEPOSIT_CENTS",
    "PAYMENT_METHODS",
    "PAYMENT_SPEC",
    "RESERVATION_SPEC",
    "RESERVATION_STATUSES",
    "SPECS",
    "TOOL_CATEGORIES",
    "TOOL_SPEC",
    "TOOL_STATUSES",
    "deposit_cents",
    "due_at",
    "grams_from_kg",
    "late_days",
    "loan_days",
    "overdue_fine_cents",
    "renewed_due_at",
)
