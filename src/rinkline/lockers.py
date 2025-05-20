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
from rinkline.errors import ConflictError, ValidationError
from rinkline.lockers_reports import (
    deposit_cents,
    occupancy,
    overdue,
    overdue_fee_cents,
    renewal_terms,
    rent_cents,
)
from rinkline.lockers_services import (
    AUDIT_SPEC,
    CONDITIONS,
    CONTENTS_KINDS,
    HYGIENE_LEVELS,
    INSPECTION_SPEC,
    KEY_FEE_CENTS,
    KEY_REASONS,
    KEY_SPEC,
    LOCKER_SPEC,
    OUT_OF_SERVICE,
    RENEWAL_SPEC,
    SPECS,
    TRANSFER_SPEC,
    issue_key,
    key_fee_cents,
    locker_summary,
    record_audit,
    request_key,
)
from rinkline.lockers_waitlist import assign, release, renew, transfer
from rinkline.store import Record

__all__ = (
    "AUDIT_SPEC",
    "COMMANDS",
    "CONDITIONS",
    "CONTENTS_KINDS",
    "HYGIENE_LEVELS",
    "INSPECTION_SPEC",
    "KEY_FEE_CENTS",
    "KEY_REASONS",
    "KEY_SPEC",
    "LOCKER_SPEC",
    "OUT_OF_SERVICE",
    "RENEWAL_SPEC",
    "SPECS",
    "TRANSFER_SPEC",
    "assign",
    "deposit_cents",
    "issue_key",
    "key_fee_cents",
    "locker_summary",
    "occupancy",
    "overdue",
    "overdue_fee_cents",
    "record_audit",
    "release",
    "renew",
    "renewal_terms",
    "rent_cents",
    "request_key",
    "transfer",
)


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


audit_add = commands.delegate(
    record_audit,
    "locker_id:int",
    "audited_at",
    "@actor",
    "contents_kind",
    "hygiene",
    "action?",
)


key_replace = commands.delegate(
    request_key,
    "locker_id:int",
    "requested_at",
    "reason",
    "holder_name?",
)


key_issue = commands.delegate(issue_key, "id:int", "at")


summary = commands.delegate(locker_summary)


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
