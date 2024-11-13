"""Lockers: rent, inspections, audits, and key replacements.

Rules unique to this slice:
- Rent is monthly by size (small 1500 cents, large 2500) and
  prorated per started day over a 30-day month, rounded up to
  the cent. The deposit is one month's rent for small lockers
  and 1.5x for large ones. Overdue days cost 100 cents each,
  capped at the deposit.
- A locker in maintenance or retired cannot be assigned;
  releasing clears the holder. Holder names are personal data,
  so listing lockers needs an operator, while occupancy counts
  by zone expose no names and stay viewer.
- Inspections are stamped with the inspecting actor. A damaged
  or lock-fault finding takes an available locker out of service
  at once; returning needs the latest inspection to be good.
- Renewal extends from the paid-until date when renewed early,
  and from the renewal date inside a 7-day grace window.
  Transferring keeps the same paid term and deposit, recorded,
  so deposit refunds go to the right person.
- Audits look inside: contents kind and hygiene are recorded by
  the authenticated auditor, and a hazard finding on an
  available locker pulls it into maintenance in the same
  transaction. What is inside someone's locker is sensitive, so
  the audit register needs a manager.
- A replacement key is priced by reason — lost or stolen 1200
  cents, broken 600 — derived, never typed, and only for an
  occupied locker whose holder is named on the row. Waiving the
  fee is a manager act; issuing the key is desk work.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.lockers_reports import (
    MAX_RENT_DAYS,
    MONTHLY_RENT_CENTS,
    deposit_cents,
    occupancy,
    overdue,
    overdue_fee_cents,
    renewal_terms,
    rent_cents,
)
from rinkline.lockers_waitlist import assign, release, renew, transfer
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "COMMANDS",
    "SPECS",
    "assign",
    "deposit_cents",
    "occupancy",
    "overdue",
    "overdue_fee_cents",
    "release",
    "renew",
    "renewal_terms",
    "rent_cents",
    "transfer",
]

CONDITIONS = ("good", "damaged", "unclean", "lock_fault")
OUT_OF_SERVICE = ("damaged", "lock_fault")
CONTENTS_KINDS = ("empty", "kit", "clothing", "food", "other")
HYGIENE_LEVELS = ("good", "poor", "hazard")
KEY_REASONS = ("lost", "broken", "stolen")
KEY_FEE_CENTS = {"lost": 1200, "broken": 600, "stolen": 1200}


def key_fee_cents(reason: str) -> int:
    """Exact replacement-key fee by reason."""
    try:
        return KEY_FEE_CENTS[reason]
    except KeyError:
        raise ValidationError(f"unknown key replacement reason {reason!r}") from None


def _validate_inspection(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    if locker["status"] == "retired":
        raise ConflictError(f"locker {locker['label']!r} is retired")


def _validate_renewal(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")


def _validate_transfer(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")
    if str(values["to_holder"]).lower() == str(values["from_holder"]).lower():
        raise ValidationError("to_holder already holds this locker")


def _validate_audit(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    if creating(values) and locker["status"] == "retired":
        raise ConflictError(f"locker {locker['label']!r} is retired")
    if values["contents_kind"] == "empty" and values["hygiene"] == "hazard":
        raise ValidationError("an empty locker cannot be a hygiene hazard")


def _validate_key_replacement(store: Store, values: Record) -> None:
    locker = store.get("lockers", int(values["locker_id"]))
    if creating(values):
        commands.guard_status(locker, ("occupied",), f"locker {locker['label']!r} is {{status}}")
        values["fee_cents"] = key_fee_cents(str(values["reason"]))
        if not str(values.get("holder_name") or "").strip():
            values["holder_name"] = locker["holder_name"]


LOCKER_SPEC = spec(
    "lockers",
    label=text(max_length=40),
    size=text(choices=tuple(MONTHLY_RENT_CENTS)),
    zone=text(max_length=40),
    status=status("available", ("available", "occupied", "maintenance", "retired")),
    holder_name=text(required=False),
    assigned_at=stamp(required=False),
    rented_until=stamp(required=False),
    deposit_cents=money(default=0),
    rent_cents=money(default=0),
    unique=("label",),
    transitions={
        "available": ("occupied", "maintenance", "retired"),
        "occupied": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

INSPECTION_SPEC = spec(
    "locker_inspections",
    locker_id=ref(),
    inspected_at=stamp(),
    condition=text(choices=CONDITIONS),
    notes=text(max_length=300, required=False, default=""),
    inspector_name=text(),
    status=status("recorded", ("recorded", "action_required", "cleared")),
    transitions={"action_required": ("cleared",)},
    before_create=_validate_inspection,
)

RENEWAL_SPEC = spec(
    "locker_renewals",
    locker_id=ref(),
    renewed_at=stamp(),
    days=count(minimum=1, maximum=MAX_RENT_DAYS),
    rent_cents=money(),
    overdue_fee_cents=money(default=0),
    previous_until=stamp(),
    new_until=stamp(),
    before_create=_validate_renewal,
)

TRANSFER_SPEC = spec(
    "locker_transfers",
    locker_id=ref(),
    from_holder=text(),
    to_holder=text(),
    transferred_at=stamp(),
    before_create=_validate_transfer,
)

AUDIT_SPEC = spec(
    "locker_audits",
    locker_id=ref(),
    audited_at=stamp(),
    auditor_name=text(),
    contents_kind=text(choices=CONTENTS_KINDS),
    hygiene=text(choices=HYGIENE_LEVELS),
    action=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded", "cleared")),
    transitions={"recorded": ("cleared",)},
    validate=_validate_audit,
)

KEY_SPEC = spec(
    "locker_key_replacements",
    locker_id=ref(),
    requested_at=stamp(),
    reason=text(choices=KEY_REASONS),
    fee_cents=money(default=0),
    status=status("requested", ("requested", "issued", "waived", "cancelled")),
    issued_at=stamp(required=False),
    holder_name=text(),
    transitions={"requested": ("issued", "waived", "cancelled")},
    validate=_validate_key_replacement,
)

SPECS = {
    s.table: s
    for s in (LOCKER_SPEC, INSPECTION_SPEC, RENEWAL_SPEC, TRANSFER_SPEC, AUDIT_SPEC, KEY_SPEC)
}


# -- service layer ---------------------------------------------------
def record_audit(
    store: Store,
    locker_id: int,
    audited_at: str,
    auditor_name: str,
    contents_kind: str,
    hygiene: str,
    action: str = "",
) -> Record:
    """Audit a locker's contents; a hazard pulls it from service."""
    parse_ts(audited_at, "audited_at")
    locker = store.get("lockers", locker_id)
    with store.transaction():
        entry = store.create(
            "locker_audits",
            {
                "locker_id": locker_id,
                "audited_at": audited_at,
                "auditor_name": auditor_name,
                "contents_kind": contents_kind,
                "hygiene": hygiene,
                "action": action,
            },
        )
        entry["locker_status"] = locker["status"]
        if hygiene == "hazard" and locker["status"] == "available":
            store.transition("lockers", locker_id, "maintenance")
            entry["locker_status"] = "maintenance"
    return entry


def request_key(
    store: Store, locker_id: int, requested_at: str, reason: str, holder_name: str = ""
) -> Record:
    """Request a replacement key; fee derived from the reason."""
    parse_ts(requested_at, "requested_at")
    return store.create(
        "locker_key_replacements",
        {
            "locker_id": locker_id,
            "requested_at": requested_at,
            "reason": reason,
            "holder_name": holder_name,
        },
    )


def issue_key(store: Store, replacement_id: int, at: str) -> Record:
    """Issue a requested replacement key at an explicit date."""
    parse_ts(at, "at")
    entry = store.get("locker_key_replacements", replacement_id)
    if entry["status"] != "requested":
        raise ConflictError(f"key replacement #{replacement_id} is {entry['status']}")
    if parse_ts(at) < parse_ts(str(entry["requested_at"])):
        raise ValidationError("key issued before it was requested")
    return store.transition("locker_key_replacements", replacement_id, "issued", {"issued_at": at})


def locker_summary(store: Store) -> Record:
    """Occupancy, audits, and key money for the manager."""
    lockers = store.list("lockers")
    audits = store.list("locker_audits")
    keys = store.list("locker_key_replacements")
    return {
        "lockers": len(lockers),
        "by_status": commands.counts_by(
            lockers, "status", ("available", "occupied", "maintenance", "retired")
        ),
        "audits": len(audits),
        "hazard_audits": commands.count_where(audits, "hygiene", "hazard"),
        "key_replacements": len(keys),
        "key_fees_cents": commands.sum_where(keys, "fee_cents", "status", "issued"),
        "key_fees_waived_cents": commands.sum_where(keys, "fee_cents", "status", "waived"),
    }


# -- CLI layer -------------------------------------------------------
add_locker = commands.creator("lockers", ("label", "size", "zone"))
list_lockers = commands.lister("lockers", order="label", filters=("size", "status", "zone"))
retire_locker = commands.transitioner("lockers", "retired")
list_inspections = commands.lister(
    "locker_inspections", order="inspected_at", int_filters=("locker_id",)
)
list_transfers = commands.lister(
    "locker_transfers", order="transferred_at", int_filters=("locker_id",)
)
list_audits = commands.lister(
    "locker_audits", order="audited_at", filters=("hygiene", "status"), int_filters=("locker_id",)
)
clear_audit = commands.transitioner("locker_audits", "cleared")
list_keys = commands.lister(
    "locker_key_replacements", order="requested_at", filters=("status",), int_filters=("locker_id",)
)
waive_key = commands.transitioner("locker_key_replacements", "waived")


@commands.options("id", "inspected_at", "condition", "notes")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an inspection; serious findings pull the locker from use."""
    locker = ctx.store.get("lockers", commands.require_int(args, "id"))
    condition = commands.require(args, "condition")
    if condition not in CONDITIONS:
        raise ValidationError(f"condition must be one of {', '.join(CONDITIONS)}: {condition!r}")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "locker_inspections",
            {
                "locker_id": locker["id"],
                "inspected_at": commands.require(args, "inspected_at"),
                "condition": condition,
                "notes": args.get("notes", ""),
                "inspector_name": ctx.actor.name,
                "status": "recorded" if condition == "good" else "action_required",
            },
        )
        if condition in OUT_OF_SERVICE and locker["status"] == "available":
            ctx.store.transition("lockers", int(locker["id"]), "maintenance")
            entry["locker_status"] = "maintenance"
        else:
            entry["locker_status"] = locker["status"]
    return entry


@commands.options("id")
def start_maintenance(ctx: commands.Context, args: commands.Args) -> Record:
    locker = commands.get_guarded(
        ctx, "lockers", args, ("available",), "locker #{id} is {status}; release it first"
    )
    return ctx.store.transition("lockers", int(locker["id"]), "maintenance")


@commands.options("id")
def return_to_service(ctx: commands.Context, args: commands.Args) -> Record:
    """Back to available only when the latest inspection says good."""
    locker = commands.get_guarded(
        ctx, "lockers", args, ("maintenance",), "locker #{id} is {status}"
    )
    inspections = ctx.store.list(
        "locker_inspections", where={"locker_id": locker["id"]}, order="inspected_at"
    )
    if not inspections or inspections[-1]["condition"] != "good":
        raise ConflictError(f"locker {locker['label']!r} needs a good inspection before returning")
    with ctx.store.transaction():
        updated = ctx.store.transition("lockers", int(locker["id"]), "available")
        for entry in inspections:
            if entry["status"] == "action_required":
                ctx.store.transition("locker_inspections", int(entry["id"]), "cleared")
    return updated


@commands.options("size", "days")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    size = commands.require(args, "size")
    days = commands.require_int(args, "days")
    return {
        "size": size,
        "days": days,
        "rent_cents": rent_cents(size, days),
        "deposit_cents": deposit_cents(size),
        "total_due_cents": rent_cents(size, days) + deposit_cents(size),
    }


@commands.options("locker_id", "audited_at", "contents_kind", "hygiene", "action")
def audit_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Audit a locker's contents and hygiene."""
    return record_audit(
        ctx.store,
        commands.require_int(args, "locker_id"),
        commands.require(args, "audited_at"),
        ctx.actor.name,
        commands.require(args, "contents_kind"),
        commands.require(args, "hygiene"),
        args.get("action", ""),
    )


@commands.options("locker_id", "requested_at", "reason", "holder_name")
def key_replace(ctx: commands.Context, args: commands.Args) -> Record:
    """Request a replacement key; fee derived."""
    return request_key(
        ctx.store,
        commands.require_int(args, "locker_id"),
        commands.require(args, "requested_at"),
        commands.require(args, "reason"),
        args.get("holder_name", ""),
    )


@commands.options("id", "at")
def key_issue(ctx: commands.Context, args: commands.Args) -> Record:
    """Issue a requested replacement key."""
    return issue_key(ctx.store, commands.require_int(args, "id"), commands.require(args, "at"))


@commands.options()
def summary(ctx: commands.Context, _args: commands.Args) -> Record:
    """Locker summary (manager)."""
    return locker_summary(ctx.store)


COMMANDS = commands.registry(
    "lockers",
    ("add", "Add a locker to a zone.", add_locker),
    ("list", "List lockers (holder names are sensitive).", list_lockers),
    ("quote", "Rent and deposit for a size and term.", quote),
    ("transfers", "Transfer history (manager).", list_transfers),
    ("inspect", "Inspect a locker; faults pull it from use.", inspect),
    ("inspections", "List locker inspections.", list_inspections),
    ("maintenance", "Take an available locker into maintenance.", start_maintenance),
    ("return-to-service", "Return after a good inspection.", return_to_service),
    ("overdue", "Overdue lockers as of a date.", overdue),
    ("occupancy", "Occupancy by zone, no names.", occupancy),
    ("retire", "Retire a locker permanently.", retire_locker),
    ("audit-add", "Audit a locker's contents.", audit_add),
    ("audits", "Locker audits (contents sensitive).", list_audits),
    ("audit-clear", "Clear a locker audit (manager).", clear_audit),
    ("key-replace", "Request a replacement key.", key_replace),
    ("keys", "Key replacements (manager).", list_keys),
    ("key-issue", "Issue a replacement key.", key_issue),
    ("key-waive", "Waive a key fee (manager).", waive_key),
    ("summary", "Locker summary (manager).", summary),
)
