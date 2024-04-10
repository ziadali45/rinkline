"""Equipment register: assets, check-out, service, book value.

The maintenance slice tracks tasks; this slice tracks the kit
itself. Rules unique to the register:
- Every asset has a unique tag and a service interval in days.
  The next service is due from the last service (or purchase, if
  never serviced) plus the interval, computed at an explicit
  date, so overdue plant cannot hide behind a stale status.
- Fixed plant (resurfacer, compressor, dehumidifier) cannot be
  checked out; portable kit can, for at most 14 days, to a named
  person. Returning damaged kit sends it straight to maintenance
  instead of back into the pool, and late returns say by how many
  whole days.
- A service record is its own row with technician, work, exact
  cost in cents, and labour minutes; recording one folds the
  service date and the next due date back onto the asset in the
  same transaction, and returns maintained kit to service.
- Book value is straight-line over the category life in years,
  exact cents, floored at a tenth of purchase price as scrap
  value, computed at an explicit date for the manager summary.
  Purchase prices are sensitive and stay at manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, stamp, status, text

# category -> (life_years, portable)
CATEGORIES: dict[str, tuple[int, bool]] = {
    "resurfacer": (12, False),
    "edger": (8, True),
    "skate_sharpener": (10, True),
    "compressor": (15, False),
    "dehumidifier": (10, False),
    "boards": (20, True),
    "goal_frame": (6, True),
    "timing_system": (7, True),
}
MAX_CHECKOUT_DAYS = 14
SCRAP_FRACTION = 0.10
RETURN_CONDITIONS = ("good", "damaged")


def service_due_at(item: Record) -> str:
    base = item.get("last_serviced_at") or item["purchased_at"]
    due = parse_ts(str(base)) + timedelta(days=int(item["service_interval_days"]))
    return format_ts(due)


def book_value_cents(item: Record, at: str) -> int:
    """Straight-line value at a date, floored at scrap value."""
    life_years, _portable = CATEGORIES[str(item["category"])]
    price = int(item["purchase_price_cents"])
    age_days = (parse_ts(at, "at") - parse_ts(str(item["purchased_at"]))).days
    if age_days < 0:
        raise ValidationError("valuation date is before purchase")
    life_days = life_years * 365
    remaining = max(0, life_days - age_days)
    straight = price * remaining // life_days
    scrap = int(price * SCRAP_FRACTION)
    return max(straight, scrap)


def _validate_item(_store: Store, values: Record) -> None:
    if int(values["purchase_price_cents"]) < 1:
        raise ValidationError("purchase_price_cents must be at least 1")


ITEM_SPEC = Spec(
    table="equipment_items",
    fields=(
        text("asset_tag", 40),
        text("name", 120),
        text("category", choices=tuple(CATEGORIES)),
        text("location"),
        money("purchase_price_cents", maximum=100_000_000),
        stamp("purchased_at"),
        count("service_interval_days", minimum=7, maximum=730),
        stamp("last_serviced_at", required=False),
        status(
            "in_service",
            ("in_service", "checked_out", "maintenance", "retired"),
        ),
        text("checked_out_to", required=False),
        stamp("checked_out_at", required=False),
        stamp("due_back_at", required=False),
    ),
    unique=("asset_tag",),
    transitions={
        "in_service": ("checked_out", "maintenance", "retired"),
        "checked_out": ("in_service", "maintenance"),
        "maintenance": ("in_service", "retired"),
    },
    validate=_validate_item,
)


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


SERVICE_SPEC = Spec(
    table="equipment_service",
    fields=(
        count("equipment_id", minimum=1),
        stamp("serviced_at"),
        text("technician"),
        text("work", 300),
        money("cost_cents"),
        count("labour_minutes", minimum=1, maximum=10_000),
        stamp("next_due_at", required=False),
        status("recorded", ("recorded",)),
    ),
    before_create=_validate_service,
)

SPECS = {spec.table: spec for spec in (ITEM_SPEC, SERVICE_SPEC)}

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


def _enrich_item(_ctx: commands.Context, item: Record) -> None:
    item["service_due_at"] = service_due_at(item)
    item["portable"] = CATEGORIES[str(item["category"])][1]


show_item = commands.shower("equipment_items", enrich=_enrich_item)


@commands.options("id", "to", "at", "days")
def checkout(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(
        ctx, "equipment_items", args, ("in_service",), "asset #{id} is {status}"
    )
    if not CATEGORIES[str(item["category"])][1]:
        raise ConflictError(f"{item['category']} is fixed plant and stays put")
    at = commands.require_date(args, "at")
    days = commands.optional_int(args, "days", 1)
    if not 1 <= days <= MAX_CHECKOUT_DAYS:
        raise ValidationError(f"checkout runs 1-{MAX_CHECKOUT_DAYS} days")
    return ctx.store.transition(
        "equipment_items",
        int(item["id"]),
        "checked_out",
        {
            "checked_out_to": commands.require(args, "to"),
            "checked_out_at": format_ts(at),
            "due_back_at": format_ts(at + timedelta(days=days)),
        },
    )


@commands.options("id", "at", "condition")
def return_item(ctx: commands.Context, args: commands.Args) -> Record:
    item = commands.get_guarded(
        ctx, "equipment_items", args, ("checked_out",), "asset #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(item["checked_out_at"])):
        raise ValidationError("return is before check-out")
    condition = args.get("condition", "good")
    if condition not in RETURN_CONDITIONS:
        raise ValidationError(f"condition must be one of {', '.join(RETURN_CONDITIONS)}")
    target = "maintenance" if condition == "damaged" else "in_service"
    done = ctx.store.transition(
        "equipment_items",
        int(item["id"]),
        target,
        {"checked_out_to": None, "checked_out_at": None, "due_back_at": None},
    )
    due_back = parse_ts(str(item["due_back_at"]))
    done["late_days"] = max(0, (at - due_back).days)
    done["condition"] = condition
    return done


@commands.options(
    "equipment_id", "serviced_at", "technician", "work", "cost_cents", "labour_minutes"
)
def record_service(ctx: commands.Context, args: commands.Args) -> Record:
    """Record service and fold dates/status back onto the asset."""
    item = ctx.store.get("equipment_items", commands.require_int(args, "equipment_id"))
    keys = ("equipment_id", "serviced_at", "technician", "work", "cost_cents", "labour_minutes")
    with ctx.store.transaction():
        entry = ctx.store.create("equipment_service", commands.pick(args, keys))
        changes: dict[str, object] = {"last_serviced_at": entry["serviced_at"]}
        if item["status"] == "maintenance":
            changes["status"] = "in_service"
        updated = ctx.store.update("equipment_items", int(item["id"]), changes)
    entry["asset_tag"] = item["asset_tag"]
    entry["asset_status"] = updated["status"]
    return entry


@commands.options("at", "within_days")
def service_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Assets due service by a horizon from an explicit date."""
    at = commands.require_date(args, "at")
    within = commands.optional_int(args, "within_days", 30)
    if within < 0:
        raise ValidationError("within_days must not be negative")
    horizon = at + timedelta(days=within)
    rows = []
    for item in ctx.store.list("equipment_items", order="asset_tag"):
        if item["status"] == "retired":
            continue
        due = parse_ts(service_due_at(item))
        if due <= horizon:
            item["service_due_at"] = format_ts(due)
            item["overdue"] = due < at
            rows.append(item)
    rows.sort(key=lambda row: str(row["service_due_at"]))
    return rows


@commands.options("at")
def overdue_returns(ctx: commands.Context, args: commands.Args) -> list[Record]:
    at = commands.require_date(args, "at")
    rows = []
    for item in ctx.store.list("equipment_items", where={"status": "checked_out"}):
        due_back = parse_ts(str(item["due_back_at"]))
        if due_back < at:
            item["late_days"] = (at - due_back).days
            rows.append(item)
    rows.sort(key=lambda row: str(row["due_back_at"]))
    return rows


@commands.options("at")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Register value at a date: purchase total and book value."""
    at = commands.require(args, "at")
    parse_ts(at, "at")
    rows = [row for row in ctx.store.list("equipment_items") if row["status"] != "retired"]
    return {
        "at": format_ts(parse_ts(at, "at")),
        "assets": len(rows),
        "by_status": commands.by_status(rows),
        "purchase_total_cents": commands.total_cents(rows, "purchase_price_cents"),
        "book_value_cents": sum(book_value_cents(row, at) for row in rows),
    }


COMMANDS = (
    commands.cmd("equipment add", "Register an asset (price sensitive).", add_item),
    commands.cmd("equipment list", "List assets by tag.", list_items),
    commands.cmd("equipment show", "Show an asset and its service due date.", show_item),
    commands.cmd("equipment checkout", "Check portable kit out to a person.", checkout),
    commands.cmd("equipment return", "Return kit; damage goes to maintenance.", return_item),
    commands.cmd("equipment service", "Record a service visit.", record_service),
    commands.cmd("equipment service-history", "Service rows for an asset.", list_service),
    commands.cmd("equipment service-due", "Assets due service by a horizon.", service_due),
    commands.cmd("equipment overdue-returns", "Checked-out kit past due back.", overdue_returns),
    commands.cmd("equipment retire", "Retire an asset permanently.", retire_item),
    commands.cmd("equipment summary", "Register book value at a date (manager).", summary),
)
