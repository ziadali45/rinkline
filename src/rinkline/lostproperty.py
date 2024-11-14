"""Lost property: deadlines, claims, storage bins, and donations.

Rules unique to this slice:
- How long the rink keeps an item depends on what it is:
  documents 30 days (they go to the issuer), electronics 60,
  everything else 90. The claim deadline is computed from the
  found date.
- Electronics and documents are only handed over against
  verified ID; a scarf just needs a name. Claims after the
  deadline are refused. Every claim attempt is recorded,
  including refused ones and why, so a second person claiming
  the same phone is visible instead of anecdotal.
- Items move between the rink office, the skate desk, and
  storage; each transfer is a row and the item's location
  follows it. Search scores stored items against the words a
  claimant actually uses, and ageing buckets stored items by
  days left to their deadline at an explicit date.
- Storage bins are coded, located, and capacity-counted. A bin
  audit stamps the explicit audit date and the counted items;
  a bin counted at or over capacity reads full until the next
  audit says otherwise, so "where is it" never ends at a bin
  nobody can open because it is stuffed.
- Donations leave in batches to a named charity: clothing,
  skates, or mixed, an exact item count, prepared by the
  authenticated actor, and collected against a receipt
  reference. A batch cannot be collected twice, and the summary
  reconciles donated items against batches.
- Disposal follows the category and is a separate manager
  action so nothing vanishes on a list command. Claimant names
  and attempt history need a manager; listing needs an operator.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.lostproperty_search import (
    DISPOSAL_ROUTE,
    KEEP_DAYS,
    ageing,
    ageing_bucket,
    claim_deadline,
    match_score,
    search,
    sweep,
    tokens,
    transfer,
)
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

__all__ = [
    "COMMANDS",
    "SPECS",
    "ageing",
    "ageing_bucket",
    "claim_deadline",
    "match_score",
    "search",
    "sweep",
    "tokens",
    "transfer",
]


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


# -- CLI layer -------------------------------------------------------
list_items = commands.lister("lost_items", order="found_at", filters=("category", "status"))
list_attempts = commands.lister(
    "lost_claim_attempts", order="attempted_at", int_filters=("item_id",)
)
list_transfers = commands.lister("lost_transfers", order="transferred_at", int_filters=("item_id",))
report_found = commands.creator(
    "lost_items",
    ("description", "category", "found_at", "found_location"),
    stamp_actor="finder_name",
)
add_bin = commands.creator("lost_storage_bins", ("code", "location", "capacity_items"))
list_bins = commands.lister("lost_storage_bins", order="code", filters=("status",))
retire_bin = commands.transitioner("lost_storage_bins", "retired")
list_donations = commands.lister(
    "donation_batches", order="collected_at", filters=("category", "status")
)


def _record_attempt(
    ctx: commands.Context,
    item: Record,
    claimant: str,
    attempted_at: str,
    id_verified: bool,
    outcome: str,
    note: str,
) -> None:
    ctx.store.create(
        "lost_claim_attempts",
        {
            "item_id": item["id"],
            "claimant_name": claimant,
            "attempted_at": attempted_at,
            "id_verified": id_verified,
            "outcome": outcome,
            "note": note,
        },
    )


@commands.options("id", "claimant_name", "claimed_at", "id_verified")
def claim(ctx: commands.Context, args: commands.Args) -> Record:
    """Hand an item over, recording the attempt either way it ends."""
    item = ctx.store.get("lost_items", commands.require_int(args, "id"))
    claimant = commands.require(args, "claimant_name")
    claimed_at = commands.require(args, "claimed_at")
    id_verified = commands.flag_value(args, "id_verified")
    if item["status"] != "stored":
        _record_attempt(
            ctx,
            item,
            claimant,
            claimed_at,
            id_verified,
            "refused_status",
            f"item is {item['status']}",
        )
        raise ConflictError(f"item #{item['id']} is already {item['status']}")
    if parse_ts(claimed_at, "claimed_at") > parse_ts(str(item["claim_deadline"])):
        _record_attempt(
            ctx,
            item,
            claimant,
            claimed_at,
            id_verified,
            "refused_deadline",
            f"deadline {item['claim_deadline']} passed",
        )
        raise ConflictError(
            f"claim deadline {item['claim_deadline']} has passed for item #{item['id']}"
        )
    if item["category"] in ID_REQUIRED and not id_verified:
        _record_attempt(
            ctx,
            item,
            claimant,
            claimed_at,
            id_verified,
            "refused_id",
            f"{item['category']} needs verified ID",
        )
        raise ValidationError(f"{item['category']} claims require verified ID")
    with ctx.store.transaction():
        _record_attempt(ctx, item, claimant, claimed_at, id_verified, "accepted", "")
        updated = ctx.store.transition(
            "lost_items",
            int(item["id"]),
            "claimed",
            {"claimant_name": claimant, "claimed_at": claimed_at, "id_verified": id_verified},
        )
    updated["attempts"] = ctx.store.count("lost_claim_attempts", {"item_id": item["id"]})
    return updated


@commands.options("id", "at")
def dispose(ctx: commands.Context, args: commands.Args) -> Record:
    item = ctx.store.get("lost_items", commands.require_int(args, "id"))
    at = parse_ts(commands.require(args, "at"), "at")
    commands.guard_status(item, ("stored",), "item #{id} is already {status}")
    if at <= parse_ts(str(item["claim_deadline"])):
        raise ConflictError(f"item #{item['id']} must be kept until {item['claim_deadline']}")
    route = DISPOSAL_ROUTE[str(item["category"])]
    updated = ctx.store.transition("lost_items", int(item["id"]), route)
    updated["disposal_route"] = route
    return updated


@commands.options("id", "at", "items_counted")
def bin_audit(ctx: commands.Context, args: commands.Args) -> Record:
    """Audit a storage bin against its capacity."""
    return audit_bin(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require_date(args, "at"),
        commands.require_int(args, "items_counted"),
    )


@commands.options("charity_name", "collected_at", "item_count", "category")
def donation_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Prepare a donation batch (manager)."""
    return prepare_donation(
        ctx.store,
        commands.require(args, "charity_name"),
        commands.require(args, "collected_at"),
        commands.require_int(args, "item_count"),
        commands.require(args, "category"),
        ctx.actor.name,
    )


@commands.options("id", "at", "receipt_ref")
def donation_collect(ctx: commands.Context, args: commands.Args) -> Record:
    """Collect a donation batch against a receipt (manager)."""
    return collect_donation(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "at"),
        commands.require(args, "receipt_ref"),
    )


@commands.options("at")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Lost property summary at an explicit date (manager)."""
    return lost_summary(ctx.store, commands.require_date(args, "at"))


COMMANDS = commands.registry(
    "lost",
    ("report", "Log a found item; deadline computed.", report_found),
    ("list", "List lost property (claimants are sensitive).", list_items),
    ("claim", "Hand an item to its claimant.", claim),
    ("search", "Search stored items by claimant words.", search),
    ("attempts", "Claim attempt history (manager).", list_attempts),
    ("transfer", "Move a stored item, with a trail.", transfer),
    ("transfers", "List item transfers.", list_transfers),
    ("ageing", "Stored items by days to deadline.", ageing),
    ("sweep", "Items past deadline at a date.", sweep),
    ("dispose", "Donate or dispose past-deadline items.", dispose),
    ("bin-add", "Add a storage bin (manager).", add_bin),
    ("bins", "Storage bins.", list_bins),
    ("bin-audit", "Audit a storage bin.", bin_audit),
    ("bin-retire", "Retire a storage bin (manager).", retire_bin),
    ("donation-add", "Prepare a donation batch (manager).", donation_add),
    ("donations", "Donation batches (manager).", list_donations),
    ("donation-collect", "Collect a donation batch (manager).", donation_collect),
    ("summary", "Lost property summary (manager).", summary),
)
