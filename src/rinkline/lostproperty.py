"""Lost property: deadlines, claims, attempts, transfers, disposal.

Rules unique to this slice:
- How long the rink keeps an item depends on what it is: documents
  30 days (they go to the issuer), electronics 60, everything else
  90. The claim deadline is computed from the found date.
- Electronics and documents are only handed over against verified
  ID; a scarf just needs a name. Claims after the deadline are
  refused: by then the item has been disposed of or donated.
- Every claim attempt is recorded, including the refused ones and
  why, so a second person claiming the same phone is visible
  instead of anecdotal. Claimant names are personal data: attempt
  history needs a manager, listing needs an operator.
- Items move between the rink office, the skate desk, and storage;
  each transfer is a row and the item's location follows it, so
  "where is it" always has one answer with a trail behind it.
- Search scores stored items against the words a claimant actually
  uses: category matches weigh most, then description, then where
  it was found. Ageing buckets stored items by days left to their
  deadline at an explicit date, so disposal day is planned.
- Disposal follows the category: clothing and skates are donated,
  the rest is disposed. Sweeping lists what is past deadline at an
  explicit date; disposing is a separate manager action so nothing
  vanishes on a list command.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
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
from rinkline.store import Record, Spec, Store, flag, ref, stamp, status, text

ID_REQUIRED = ("electronics", "documents")
ATTEMPT_OUTCOMES = ("accepted", "refused_id", "refused_deadline", "refused_status")


def _validate_item(_store: Store, values: Record) -> None:
    if len(str(values["description"]).strip()) < 5:
        raise ValidationError("description needs at least 5 characters to identify the item")
    values["claim_deadline"] = claim_deadline(str(values["category"]), str(values["found_at"]))


ITEM_SPEC = Spec(
    table="lost_items",
    fields=(
        text("description", 300),
        text("category", choices=tuple(KEEP_DAYS)),
        stamp("found_at"),
        text("found_location", 120),
        text("finder_name"),
        status("stored", ("stored", "claimed", "donated", "disposed")),
        stamp("claim_deadline", required=False),
        text("claimant_name", required=False),
        stamp("claimed_at", required=False),
        flag("id_verified"),
    ),
    transitions={"stored": ("claimed", "donated", "disposed")},
    before_create=_validate_item,
)


def _validate_attempt(store: Store, values: Record) -> None:
    store.get("lost_items", int(values["item_id"]))  # must exist


ATTEMPT_SPEC = Spec(
    table="lost_claim_attempts",
    fields=(
        ref("item_id"),
        text("claimant_name"),
        stamp("attempted_at"),
        flag("id_verified"),
        text("outcome", choices=ATTEMPT_OUTCOMES),
        text("note", 300, required=False, default=""),
    ),
    before_create=_validate_attempt,
)


def _validate_transfer(store: Store, values: Record) -> None:
    item = store.get("lost_items", int(values["item_id"]))
    commands.guard_status(item, ("stored",), "item #{id} is already {status}")
    if str(values["to_location"]).lower() == str(values["from_location"]).lower():
        raise ValidationError("to_location is where the item already is")
    if parse_ts(str(values["transferred_at"]), "transferred_at") < parse_ts(str(item["found_at"])):
        raise ValidationError("transferred_at is before the item was found")


TRANSFER_SPEC = Spec(
    table="lost_transfers",
    fields=(
        ref("item_id"),
        text("from_location", 120),
        text("to_location", 120),
        stamp("transferred_at"),
        text("transferred_by"),
        text("reason", 300, required=False, default=""),
    ),
    before_create=_validate_transfer,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, ATTEMPT_SPEC, TRANSFER_SPEC)}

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
            {
                "claimant_name": claimant,
                "claimed_at": claimed_at,
                "id_verified": id_verified,
            },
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


COMMANDS = (
    commands.cmd("lost report", "Log a found item; deadline computed.", report_found),
    commands.cmd("lost list", "List lost property (claimants are sensitive).", list_items),
    commands.cmd("lost claim", "Hand an item to its claimant.", claim),
    commands.cmd("lost search", "Search stored items by claimant words.", search),
    commands.cmd("lost attempts", "Claim attempt history (manager).", list_attempts),
    commands.cmd("lost transfer", "Move a stored item, with a trail.", transfer),
    commands.cmd("lost transfers", "List item transfers.", list_transfers),
    commands.cmd("lost ageing", "Stored items by days to deadline.", ageing),
    commands.cmd("lost sweep", "Items past deadline at a date.", sweep),
    commands.cmd("lost dispose", "Donate or dispose past-deadline items.", dispose),
)
