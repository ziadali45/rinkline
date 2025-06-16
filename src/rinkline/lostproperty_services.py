"""Service layer for lost property: specs, bins, donations, summary.

Split from ``lostproperty`` so the declarative and transactional
half reads separately from the CLI wiring; ``lostproperty``
re-exports these names for existing callers. Search and ageing
keep their own sibling module as before.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.lostproperty_search import KEEP_DAYS, claim_deadline
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

ID_REQUIRED = ("electronics", "documents")
ATTEMPT_OUTCOMES = ("accepted", "refused_id", "refused_deadline", "refused_status")
DONATION_CATEGORIES = ("clothing", "skates", "mixed")


def _validate_item(_store: Store, values: Record) -> None:
    if len(str(values["description"]).strip()) < 5:
        raise ValidationError("description needs at least 5 characters to identify the item")
    values["claim_deadline"] = claim_deadline(str(values["category"]), str(values["found_at"]))


def _validate_attempt(store: Store, values: Record) -> None:
    store.get("lost_items", int(values["item_id"]))  # must exist


def _validate_transfer(store: Store, values: Record) -> None:
    item = store.get("lost_items", int(values["item_id"]))
    commands.guard_status(item, ("stored",), "item #{id} is already {status}")
    if str(values["to_location"]).lower() == str(values["from_location"]).lower():
        raise ValidationError("to_location is where the item already is")
    if parse_ts(str(values["transferred_at"]), "transferred_at") < parse_ts(str(item["found_at"])):
        raise ValidationError("transferred_at is before the item was found")


def _validate_bin(_store: Store, values: Record) -> None:
    if int(values["capacity_items"]) < 1:
        raise ValidationError("capacity_items must be at least 1")


def _validate_donation(_store: Store, values: Record) -> None:
    if int(values["item_count"]) < 1:
        raise ValidationError("a donation batch holds at least one item")


ITEM_SPEC = spec(
    "lost_items",
    description=text(max_length=300),
    category=text(choices=tuple(KEEP_DAYS)),
    found_at=stamp(),
    found_location=text(max_length=120),
    finder_name=text(),
    status=status("stored", ("stored", "claimed", "donated", "disposed")),
    claim_deadline=stamp(required=False),
    claimant_name=text(required=False),
    claimed_at=stamp(required=False),
    id_verified=flag(),
    transitions={"stored": ("claimed", "donated", "disposed")},
    before_create=_validate_item,
)

ATTEMPT_SPEC = spec(
    "lost_claim_attempts",
    item_id=ref(),
    claimant_name=text(),
    attempted_at=stamp(),
    id_verified=flag(),
    outcome=text(choices=ATTEMPT_OUTCOMES),
    note=text(max_length=300, required=False, default=""),
    before_create=_validate_attempt,
)

TRANSFER_SPEC = spec(
    "lost_transfers",
    item_id=ref(),
    from_location=text(max_length=120),
    to_location=text(max_length=120),
    transferred_at=stamp(),
    transferred_by=text(),
    reason=text(max_length=300, required=False, default=""),
    before_create=_validate_transfer,
)

BIN_SPEC = spec(
    "lost_storage_bins",
    code=text(max_length=20),
    location=text(max_length=120),
    capacity_items=count(minimum=1, maximum=10_000),
    status=status("active", ("active", "full", "retired")),
    last_audited_at=stamp(required=False),
    unique=("code",),
    transitions={"active": ("full", "retired"), "full": ("active", "retired")},
    validate=_validate_bin,
)

DONATION_SPEC = spec(
    "donation_batches",
    charity_name=text(),
    collected_at=stamp(),
    item_count=count(minimum=1, maximum=10_000),
    category=text(choices=DONATION_CATEGORIES),
    receipt_ref=text(max_length=60, required=False),
    status=status("prepared", ("prepared", "collected", "void")),
    prepared_by=text(),
    transitions={"prepared": ("collected", "void")},
    validate=_validate_donation,
)

SPECS = {s.table: s for s in (ITEM_SPEC, ATTEMPT_SPEC, TRANSFER_SPEC, BIN_SPEC, DONATION_SPEC)}


# -- service layer ---------------------------------------------------
def audit_bin(store: Store, bin_id: int, at: datetime, items_counted: int) -> Record:
    """Audit a storage bin; full at or over its counted capacity."""
    if items_counted < 0:
        raise ValidationError("items_counted must not be negative")
    storage_bin = store.get("lost_storage_bins", bin_id)
    if storage_bin["status"] == "retired":
        raise ConflictError(f"bin {storage_bin['code']} is retired")
    target = "full" if items_counted >= int(storage_bin["capacity_items"]) else "active"
    with store.transaction():
        if storage_bin["status"] != target:
            store.transition("lost_storage_bins", bin_id, target)
        updated = store.update("lost_storage_bins", bin_id, {"last_audited_at": format_ts(at)})
    updated["items_counted"] = items_counted
    updated["places_left"] = max(0, int(storage_bin["capacity_items"]) - items_counted)
    return updated


def prepare_donation(
    store: Store,
    charity_name: str,
    collected_at: str,
    item_count: int,
    category: str,
    prepared_by: str,
) -> Record:
    """Prepare a donation batch for a named charity (manager)."""
    parse_ts(collected_at, "collected_at")
    return store.create(
        "donation_batches",
        {
            "charity_name": charity_name,
            "collected_at": collected_at,
            "item_count": item_count,
            "category": category,
            "prepared_by": prepared_by,
        },
    )


def collect_donation(store: Store, batch_id: int, at: str, receipt_ref: str) -> Record:
    """Collect a prepared batch against a receipt reference."""
    parse_ts(at, "at")
    batch = store.get("donation_batches", batch_id)
    if batch["status"] != "prepared":
        raise ConflictError(f"donation batch #{batch_id} is {batch['status']}")
    if not receipt_ref.strip():
        raise ValidationError("a collected batch names its receipt reference")
    return store.transition(
        "donation_batches", batch_id, "collected", {"receipt_ref": receipt_ref.strip()}
    )


def lost_summary(store: Store, at: datetime) -> Record:
    """Stored, claimed, donated, and bin pressure at a date."""
    items = store.list("lost_items")
    bins = store.list("lost_storage_bins")
    batches = store.list("donation_batches", where={"status": "collected"})
    return {
        "items": len(items),
        "by_status": commands.counts_by(
            items, "status", ("stored", "claimed", "donated", "disposed")
        ),
        "past_deadline_stored": sum(
            1
            for row in items
            if row["status"] == "stored" and parse_ts(str(row["claim_deadline"])) < at
        ),
        "bins": len(bins),
        "bins_full": commands.count_where(bins, "status", "full"),
        "donation_batches_collected": len(batches),
        "items_donated_in_batches": commands.total_cents(batches, "item_count"),
        "claim_attempts": store.count("lost_claim_attempts"),
    }
