"""Lost property: storage deadlines, claims, and disposal.

Rules unique to this slice:
- How long the rink keeps an item depends on what it is: documents
  30 days (they go to the issuer), electronics 60, everything else
  90. The claim deadline is computed from the found date.
- Electronics and documents are only handed over against verified
  ID; a scarf just needs a name. Claims after the deadline are
  refused: by then the item has been disposed of or donated.
- Disposal follows the category: clothing is donated, skates are
  absorbed into rental stock checks, the rest is disposed. Sweeping
  lists what is past deadline at an explicit date; disposing is a
  separate manager action so nothing vanishes on a list command.
- Claimant names are personal data: listing needs an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, flag, stamp, status, text

KEEP_DAYS = {
    "documents": 30,
    "electronics": 60,
    "skate": 90,
    "clothing": 90,
    "other": 90,
}
ID_REQUIRED = ("electronics", "documents")
DISPOSAL_ROUTE = {
    "clothing": "donated",
    "skate": "donated",
    "documents": "disposed",
    "electronics": "disposed",
    "other": "disposed",
}


def claim_deadline(category: str, found_at: str) -> str:
    try:
        days = KEEP_DAYS[category]
    except KeyError:
        raise ValidationError(f"unknown lost-property category {category!r}") from None
    return format_ts(parse_ts(found_at, "found_at") + timedelta(days=days))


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

SPECS = {ITEM_SPEC.table: ITEM_SPEC}

list_items = commands.lister("lost_items", order="found_at", filters=("category", "status"))


report_found = commands.creator(
    "lost_items",
    ("description", "category", "found_at", "found_location"),
    stamp_actor="finder_name",
)


@commands.options("id", "claimant_name", "claimed_at", "id_verified")
def claim(ctx: commands.Context, args: commands.Args) -> Record:
    item = ctx.store.get("lost_items", commands.require_int(args, "id"))
    commands.guard_status(item, ("stored",), "item #{id} is already {status}")
    claimed_at = commands.require(args, "claimed_at")
    if parse_ts(claimed_at, "claimed_at") > parse_ts(str(item["claim_deadline"])):
        raise ConflictError(
            f"claim deadline {item['claim_deadline']} has passed for item #{item['id']}"
        )
    id_verified = args.get("id_verified", "false").lower() in ("true", "yes", "1")
    if item["category"] in ID_REQUIRED and not id_verified:
        raise ValidationError(f"{item['category']} claims commands.require verified ID")
    return ctx.store.transition(
        "lost_items",
        int(item["id"]),
        "claimed",
        {
            "claimant_name": commands.require(args, "claimant_name"),
            "claimed_at": claimed_at,
            "id_verified": id_verified,
        },
    )


@commands.options("at")
def sweep(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Stored items past their claim deadline at an explicit date."""
    at = parse_ts(commands.require(args, "at"), "at")
    rows = []
    for item in ctx.store.list("lost_items", where={"status": "stored"}, order="found_at"):
        if parse_ts(str(item["claim_deadline"])) < at:
            item["disposal_route"] = DISPOSAL_ROUTE[str(item["category"])]
            rows.append(item)
    return rows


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
    commands.cmd("lost sweep", "Items past deadline at a date.", sweep),
    commands.cmd("lost dispose", "Donate or dispose past-deadline items.", dispose),
)
