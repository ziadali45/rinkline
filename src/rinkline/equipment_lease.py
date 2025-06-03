"""Equipment leasing: club leases, deposits, and late returns.

Rules unique to this slice:
- Lease items (training aids, spare goals, timing kit) carry a
  monthly rent and a deposit in exact cents. A lease snapshots
  both at signing, so repricing an item never rewrites a live
  lease. One item, one live lease: leasing a leased item
  refuses inside the transaction.
- Rent is whole calendar months, minimum one: a lease ending
  one day into its third month pays three months. Payments
  accumulate toward rent plus deposit and may never overpay.
- Returning records a condition inspection in the same
  transaction. Damage and late fees eat the deposit first:
  late days price at a thirtieth of the monthly rent each,
  rounded up. Whatever the deposit does not cover is owed;
  whatever remains is the refund. A damaged return sends the
  item to maintenance, not back to the shelf.
- Club contact emails and lease money are sensitive: the lease
  list and summary need a manager; the item list is viewer-safe.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

CATEGORIES = ("training_aids", "goals", "timing", "protective", "ice_tools")
CONDITIONS = ("good", "worn", "damaged")
ITEM_STATUSES = ("available", "leased", "maintenance", "retired")
LEASE_STATUSES = ("active", "returned", "cancelled")


def term_months(starts_at: datetime, ends_at: datetime) -> int:
    """Whole calendar months in a lease term, minimum one."""
    if ends_at <= starts_at:
        raise ValidationError("a lease must end after it starts")
    months = (ends_at.year - starts_at.year) * 12 + (ends_at.month - starts_at.month)
    if ends_at.day > starts_at.day:
        months += 1
    return max(1, months)


def late_fee_cents(monthly_cents: int, days_late: int) -> int:
    """Late days at a thirtieth of monthly rent, rounded up."""
    if monthly_cents <= 0:
        raise ValidationError("monthly_cents must be positive")
    if days_late < 0:
        raise ValidationError("days_late cannot be negative")
    return -(-days_late * monthly_cents // 30)


ITEM_SPEC = spec(
    "lease_items",
    code=text(max_length=20),
    name=text(max_length=80),
    category=text(choices=CATEGORIES),
    monthly_cents=count(minimum=1, maximum=1_000_000),
    deposit_cents=money(default=0),
    status=status("available", ITEM_STATUSES),
    unique=("code",),
    transitions={
        "available": ("leased", "maintenance", "retired"),
        "leased": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

LEASE_SPEC = spec(
    "equipment_leases",
    item_id=ref(),
    club_name=text(max_length=80),
    contact_email=email(),
    starts_at=stamp(),
    ends_at=stamp(),
    monthly_cents=count(minimum=1, maximum=1_000_000),
    deposit_cents=money(default=0),
    rent_due_cents=money(default=0),
    paid_cents=money(default=0),
    returned_at=text(max_length=40, required=False, default=""),
    status=status("active", LEASE_STATUSES),
    transitions={"active": ("returned", "cancelled")},
)

PAYMENT_SPEC = recorded_spec(
    "lease_payments",
    lease_id=ref(),
    paid_at=stamp(),
    amount_cents=count(minimum=1, maximum=10_000_000),
    operator_name=text(max_length=80),
)

INSPECTION_SPEC = recorded_spec(
    "lease_inspections",
    lease_id=ref(),
    inspected_at=stamp(),
    condition=text(choices=CONDITIONS),
    damage_cents=money(default=0),
    operator_name=text(max_length=80),
)

SPECS = specs_of(ITEM_SPEC, LEASE_SPEC, PAYMENT_SPEC, INSPECTION_SPEC)


def add_item(
    store: Store, code: str, name: str, category: str, monthly_cents: int, deposit_cents: int
) -> Record:
    """Add a leasable item with its rent and deposit."""
    return store.add(
        "lease_items",
        code=code,
        name=name,
        category=category,
        monthly_cents=monthly_cents,
        deposit_cents=deposit_cents,
    )


def create_lease(
    store: Store, item_id: int, club_name: str, contact_email: str, starts_at: str, ends_at: str
) -> Record:
    """Lease an available item, snapshotting rent and deposit."""
    item = store.get_in("lease_items", item_id, ("available",), "lease item")
    months = term_months(parse_ts(starts_at, "starts_at"), parse_ts(ends_at, "ends_at"))
    lease = store.add(
        "equipment_leases",
        item_id=item_id,
        club_name=club_name,
        contact_email=contact_email,
        starts_at=starts_at,
        ends_at=ends_at,
        monthly_cents=int(item["monthly_cents"]),
        deposit_cents=int(item["deposit_cents"]),
        rent_due_cents=int(item["monthly_cents"]) * months,
    )
    store.transition("lease_items", item_id, "leased")
    return lease


def total_due_cents(lease: Record) -> int:
    """Rent plus deposit owed over the lease."""
    return int(lease["rent_due_cents"]) + int(lease["deposit_cents"])


def pay_lease(
    store: Store, lease_id: int, paid_at: str, amount_cents: int, operator_name: str
) -> Record:
    """Pay toward rent plus deposit, never past the total due."""
    lease = store.get_in("equipment_leases", lease_id, ("active",), "equipment lease")
    if int(lease["paid_cents"]) + amount_cents > total_due_cents(lease):
        raise ValidationError(
            f"payment exceeds the lease total: {lease['paid_cents']} of "
            f"{total_due_cents(lease)} paid"
        )
    payment = store.add(
        "lease_payments",
        lease_id=lease_id,
        paid_at=paid_at,
        amount_cents=amount_cents,
        operator_name=operator_name,
    )
    store.patch("equipment_leases", lease_id, paid_cents=int(lease["paid_cents"]) + amount_cents)
    return payment


def return_lease(
    store: Store,
    lease_id: int,
    returned_at: str,
    condition: str,
    damage_cents: int,
    operator_name: str,
) -> Record:
    """Return an item: inspection, late fee, deposit settlement."""
    lease = store.get_in("equipment_leases", lease_id, ("active",), "equipment lease")
    returned = parse_ts(returned_at, "returned_at")
    if returned < parse_ts(str(lease["starts_at"]), "starts_at"):
        raise ValidationError("a lease cannot return before it starts")
    if condition not in CONDITIONS:
        raise ValidationError(f"unknown return condition {condition!r}")
    if condition == "good" and damage_cents:
        raise ValidationError("a good return carries no damage charge")
    store.add(
        "lease_inspections",
        lease_id=lease_id,
        inspected_at=returned_at,
        condition=condition,
        damage_cents=damage_cents,
        operator_name=operator_name,
    )
    ends = parse_ts(str(lease["ends_at"]), "ends_at")
    days_late = max(0, (returned.date() - ends.date()).days)
    fee = late_fee_cents(int(lease["monthly_cents"]), days_late)
    deductions = damage_cents + fee
    deposit = int(lease["deposit_cents"])
    closed = store.transition(
        "equipment_leases", lease_id, "returned", {"returned_at": returned_at}
    )
    store.transition(
        "lease_items",
        int(lease["item_id"]),
        "maintenance" if condition == "damaged" else "available",
    )
    return {
        **closed,
        "days_late": days_late,
        "late_fee_cents": fee,
        "deposit_refund_cents": max(0, deposit - deductions),
        "amount_owed_cents": max(0, deductions - deposit),
    }


def lease_position(store: Store, lease_id: int) -> Record:
    """One lease's money position."""
    lease = store.get("equipment_leases", lease_id)
    return {
        "lease_id": lease_id,
        "status": lease["status"],
        "rent_due_cents": lease["rent_due_cents"],
        "deposit_cents": lease["deposit_cents"],
        "paid_cents": lease["paid_cents"],
        "outstanding_cents": total_due_cents(lease) - int(lease["paid_cents"]),
    }


def leases_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Items, leases, and lease money over a window."""
    w = store.window(start, end)
    return {
        "items_by_status": w.groups("lease_items", "status", ITEM_STATUSES),
        "leases_by_status": w.groups("equipment_leases", "status", LEASE_STATUSES),
        "rent_due_cents": w.total("equipment_leases", "rent_due_cents", "starts_at"),
        "payments_cents": w.total("lease_payments", "amount_cents", "paid_at"),
        "damage_cents": w.total("lease_inspections", "damage_cents", "inspected_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(categories=CATEGORIES, conditions=CONDITIONS)
list_items = commands.lister("lease_items", order="code", filters=("category", "status"))
add = commands.delegate(
    add_item, "code", "name", "category", "monthly_cents:int", "deposit_cents:int"
)
list_leases = commands.lister("equipment_leases", order="ends_at", filters=("status",))
create = commands.delegate(
    create_lease, "item_id:int", "club_name", "contact_email", "starts_at", "ends_at"
)
pay = commands.delegate(pay_lease, "lease_id:int", "paid_at", "amount_cents:int", "@actor")
return_item = commands.delegate(
    return_lease, "lease_id:int", "returned_at", "condition", "damage_cents:int", "@actor"
)
position = commands.delegate(lease_position, "lease_id:int")
summary = commands.delegate(leases_summary, "window")

COMMANDS = commands.registry(
    "leases",
    ("catalogue", "Lease categories and conditions.", catalogue),
    ("items", "Leasable equipment.", list_items),
    ("add-item", "Add a lease item (manager).", add),
    ("list", "Equipment leases (manager).", list_leases),
    ("create", "Lease an item to a club.", create),
    ("pay", "Pay a lease.", pay),
    ("return", "Return a leased item.", return_item),
    ("position", "One lease's position (manager).", position),
    ("summary", "Lease summary (manager).", summary),
)
