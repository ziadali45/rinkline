"""Equipment register: assets, service, warranties, and disposal.

The maintenance slice tracks tasks; this slice tracks the kit
itself. Rules unique to the register:
- Every asset has a unique tag and a service interval in days.
  The next service is due from the last service (or purchase, if
  never serviced) plus the interval, computed at an explicit
  date, so overdue plant cannot hide behind a stale status.
- Fixed plant cannot be checked out; portable kit can, for at
  most 14 days, to a named person. Returning damaged kit sends
  it straight to maintenance instead of back into the pool.
- A service record is its own row with technician, work, exact
  cost in cents, and labour minutes; recording one folds the
  service date back onto the asset in the same transaction.
- Book value is straight-line over the category life in years,
  exact cents, floored at a tenth of purchase price as scrap.
- A warranty is a dated promise from a supplier with an exact
  claim limit in cents; it cannot start before the asset was
  bought or end before it starts, and one live warranty per
  asset keeps "are we covered" a single answer. Claiming needs
  the claim date inside the warranty window, stated explicitly.
- Disposal is the end of the trail: sold, donated, scrapped, or
  recycled, with proceeds in exact cents and the approving
  manager stamped from the actor. Disposing retires the asset in
  the same transaction; a checked-out asset cannot be disposed
  of from under the person holding it, and a sold asset names
  its buyer while a scrapped one must not invent one.
- Purchase prices, warranty limits, proceeds, and buyer names
  are sensitive and stay at manager.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.equipment_inspections import (
    CATEGORIES,
    book_value_cents,
    checkout,
    overdue_returns,
    record_service,
    return_item,
    service_due,
    service_due_at,
    summary,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "CATEGORIES",
    "book_value_cents",
    "checkout",
    "overdue_returns",
    "record_service",
    "return_item",
    "service_due",
    "service_due_at",
    "summary",
]

DISPOSAL_METHODS = ("sold", "donated", "scrapped", "recycled")


def _validate_item(_store: Store, values: Record) -> None:
    if int(values["purchase_price_cents"]) < 1:
        raise ValidationError("purchase_price_cents must be at least 1")


def _validate_service(store: Store, values: Record) -> None:
    item = store.get("equipment_items", int(values["equipment_id"]))
    if item["status"] == "retired":
        raise ConflictError(f"asset {item['asset_tag']} is retired")
    serviced = parse_ts(str(values["serviced_at"]), "serviced_at")
    if serviced < parse_ts(str(item["purchased_at"])):
        raise ValidationError("serviced_at is before the asset was purchased")
    if int(values["labour_minutes"]) < 1:
        raise ValidationError("labour_minutes must be at least 1")
    if not values.get("next_due_at"):
        interval = int(item["service_interval_days"])
        values["next_due_at"] = format_ts(serviced + timedelta(days=interval))


def _validate_warranty(store: Store, values: Record) -> None:
    item = store.get("equipment_items", int(values["equipment_id"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    expires = parse_ts(str(values["expires_at"]), "expires_at")
    if expires <= starts:
        raise ValidationError("warranty expires_at must be after starts_at")
    if starts < parse_ts(str(item["purchased_at"])):
        raise ValidationError("warranty starts before the asset was purchased")
    if int(values["claim_limit_cents"]) < 1:
        raise ValidationError("claim_limit_cents must be at least 1")
    if creating(values):
        live = store.list(
            "equipment_warranties", where={"equipment_id": item["id"], "status": "active"}
        )
        if live:
            raise ConflictError(f"asset {item['asset_tag']} already has a live warranty")


def _validate_disposal(store: Store, values: Record) -> None:
    item = store.get("equipment_items", int(values["equipment_id"]))
    if creating(values):
        if item["status"] == "checked_out":
            raise ConflictError(
                f"asset {item['asset_tag']} is checked out to {item['checked_out_to']}"
            )
        if parse_ts(str(values["disposed_at"])) < parse_ts(str(item["purchased_at"])):
            raise ValidationError("disposed_at is before the asset was purchased")
        if values["method"] == "sold" and not str(values.get("buyer_name") or "").strip():
            raise ValidationError("a sold asset names its buyer")
        if values["method"] in ("scrapped", "recycled") and int(values["proceeds_cents"]) > 0:
            raise ValidationError(f"{values['method']} assets record no proceeds here")
        done = store.list(
            "equipment_disposals", where={"equipment_id": item["id"], "status": "recorded"}
        )
        if done:
            raise ConflictError(f"asset {item['asset_tag']} was already disposed of")


ITEM_SPEC = spec(
    "equipment_items",
    asset_tag=text(max_length=40),
    name=text(max_length=120),
    category=text(choices=tuple(CATEGORIES)),
    location=text(),
    purchase_price_cents=money(maximum=100_000_000),
    purchased_at=stamp(),
    service_interval_days=count(minimum=7, maximum=730),
    last_serviced_at=stamp(required=False),
    status=status("in_service", ("in_service", "checked_out", "maintenance", "retired")),
    checked_out_to=text(required=False),
    checked_out_at=stamp(required=False),
    due_back_at=stamp(required=False),
    unique=("asset_tag",),
    transitions={
        "in_service": ("checked_out", "maintenance", "retired"),
        "checked_out": ("in_service", "maintenance"),
        "maintenance": ("in_service", "retired"),
    },
    validate=_validate_item,
)

SERVICE_SPEC = spec(
    "equipment_service",
    equipment_id=count(minimum=1),
    serviced_at=stamp(),
    technician=text(),
    work=text(max_length=300),
    cost_cents=money(),
    labour_minutes=count(minimum=1, maximum=10_000),
    next_due_at=stamp(required=False),
    status=status("recorded", ("recorded",)),
    before_create=_validate_service,
)

WARRANTY_SPEC = spec(
    "equipment_warranties",
    equipment_id=ref(),
    supplier=text(),
    starts_at=stamp(),
    expires_at=stamp(),
    coverage=text(max_length=300),
    claim_limit_cents=money(),
    status=status("active", ("active", "expired", "claimed", "void")),
    transitions={"active": ("expired", "claimed", "void")},
    validate=_validate_warranty,
)

DISPOSAL_SPEC = spec(
    "equipment_disposals",
    equipment_id=ref(),
    disposed_at=stamp(),
    method=text(choices=DISPOSAL_METHODS),
    proceeds_cents=money(default=0),
    approved_by=text(),
    buyer_name=text(required=False),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_disposal,
)

SPECS = {s.table: s for s in (ITEM_SPEC, SERVICE_SPEC, WARRANTY_SPEC, DISPOSAL_SPEC)}


# -- service layer ---------------------------------------------------
def add_warranty(
    store: Store,
    equipment_id: int,
    supplier: str,
    starts_at: str,
    expires_at: str,
    coverage: str,
    claim_limit_cents: int,
) -> Record:
    """Record the one live warranty for an asset (manager)."""
    return store.create(
        "equipment_warranties",
        {
            "equipment_id": equipment_id,
            "supplier": supplier,
            "starts_at": starts_at,
            "expires_at": expires_at,
            "coverage": coverage,
            "claim_limit_cents": claim_limit_cents,
        },
    )


def claim_warranty(store: Store, warranty_id: int, at: datetime) -> Record:
    """Claim inside the warranty window at an explicit date."""
    warranty = store.get("equipment_warranties", warranty_id)
    if warranty["status"] != "active":
        raise ConflictError(f"warranty #{warranty_id} is {warranty['status']}")
    if not parse_ts(str(warranty["starts_at"])) <= at < parse_ts(str(warranty["expires_at"])):
        raise ConflictError(
            f"claim date is outside the warranty window "
            f"{warranty['starts_at']} to {warranty['expires_at']}"
        )
    return store.transition("equipment_warranties", warranty_id, "claimed")


def warranties_expiring(store: Store, at: datetime, within_days: int = 30) -> list[Record]:
    """Live warranties expiring inside a horizon (manager)."""
    if not 0 <= within_days <= 365:
        raise ValidationError(f"within_days must be 0-365: {within_days}")
    horizon = at + timedelta(days=within_days)
    rows = []
    for row in store.list("equipment_warranties", where={"status": "active"}, order="expires_at"):
        expires = parse_ts(str(row["expires_at"]))
        if at <= expires <= horizon:
            item = store.get("equipment_items", int(row["equipment_id"]))
            row["asset_tag"] = item["asset_tag"]
            row["days_left"] = (expires - at).days
            rows.append(row)
    return rows


def dispose_asset(
    store: Store,
    equipment_id: int,
    disposed_at: str,
    method: str,
    proceeds_cents: int,
    approved_by: str,
    buyer_name: str = "",
) -> Record:
    """Dispose of an asset and retire it in the same transaction."""
    parse_ts(disposed_at, "disposed_at")
    item = store.get("equipment_items", equipment_id)
    values: Record = {
        "equipment_id": equipment_id,
        "disposed_at": disposed_at,
        "method": method,
        "proceeds_cents": proceeds_cents,
        "approved_by": approved_by,
    }
    if buyer_name:
        values["buyer_name"] = buyer_name
    with store.transaction():
        entry = store.create("equipment_disposals", values)
        if item["status"] != "retired":
            store.transition("equipment_items", equipment_id, "retired")
        entry["book_value_cents"] = book_value_cents(item, disposed_at)
        entry["gain_cents"] = proceeds_cents - int(entry["book_value_cents"])
    return entry


# -- CLI layer -------------------------------------------------------
add_item = commands.creator(
    "equipment_items",
    (
        "asset_tag",
        "name",
        "category",
        "location",
        "purchase_price_cents",
        "purchased_at",
        "service_interval_days",
    ),
)
list_items = commands.lister(
    "equipment_items", order="asset_tag", filters=("category", "status", "location")
)
retire_item = commands.transitioner("equipment_items", "retired")
list_service = commands.lister(
    "equipment_service", order="serviced_at", int_filters=("equipment_id",)
)
list_warranties = commands.lister(
    "equipment_warranties", order="expires_at", filters=("status",), int_filters=("equipment_id",)
)
list_disposals = commands.lister(
    "equipment_disposals", order="disposed_at", filters=("method",), int_filters=("equipment_id",)
)


def _enrich_item(_ctx: commands.Context, item: Record) -> None:
    item["service_due_at"] = service_due_at(item)
    item["portable"] = CATEGORIES[str(item["category"])][1]


show_item = commands.shower("equipment_items", enrich=_enrich_item)


@commands.options(
    "equipment_id", "supplier", "starts_at", "expires_at", "coverage", "claim_limit_cents"
)
def warranty_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a warranty (manager)."""
    return add_warranty(
        ctx.store,
        commands.require_int(args, "equipment_id"),
        commands.require(args, "supplier"),
        commands.require(args, "starts_at"),
        commands.require(args, "expires_at"),
        commands.require(args, "coverage"),
        commands.require_int(args, "claim_limit_cents"),
    )


@commands.options("id", "at")
def warranty_claim(ctx: commands.Context, args: commands.Args) -> Record:
    """Claim a warranty inside its window (manager)."""
    return claim_warranty(
        ctx.store, commands.require_int(args, "id"), commands.require_date(args, "at")
    )


@commands.options("at", "within_days")
def warranties_expiring_cmd(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Warranties expiring inside a horizon (manager)."""
    return warranties_expiring(
        ctx.store,
        commands.require_date(args, "at"),
        commands.optional_int(args, "within_days", 30),
    )


@commands.options("equipment_id", "disposed_at", "method", "proceeds_cents", "buyer_name")
def dispose(ctx: commands.Context, args: commands.Args) -> Record:
    """Dispose of an asset; it retires with the record (manager)."""
    return dispose_asset(
        ctx.store,
        commands.require_int(args, "equipment_id"),
        commands.require(args, "disposed_at"),
        commands.require(args, "method"),
        commands.optional_int(args, "proceeds_cents", 0),
        ctx.actor.name,
        args.get("buyer_name", ""),
    )


COMMANDS = commands.registry(
    "equipment",
    ("add", "Register an asset (price sensitive).", add_item),
    ("list", "List assets by tag.", list_items),
    ("show", "Show an asset and its service due date.", show_item),
    ("service-history", "Service rows for an asset.", list_service),
    ("retire", "Retire an asset permanently.", retire_item),
    ("warranty-add", "Record a warranty (manager).", warranty_add),
    ("warranties", "Equipment warranties (manager).", list_warranties),
    ("warranty-claim", "Claim a warranty (manager).", warranty_claim),
    ("warranties-expiring", "Warranties expiring soon (manager).", warranties_expiring_cmd),
    ("dispose", "Dispose of an asset (manager).", dispose),
    ("disposals", "Disposal register (manager).", list_disposals),
)
