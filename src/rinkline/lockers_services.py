"""Service layer for lockers: specs, pure rules, and domain logic.

Split from ``lockers`` so the declarative and transactional
half reads separately from the CLI wiring; ``lockers``
re-exports these names for existing callers.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.lockers_reports import (
    MAX_RENT_DAYS,
    MONTHLY_RENT_CENTS,
)
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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
