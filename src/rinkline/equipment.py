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
from rinkline.store import Record, Spec, Store, count, money, stamp, status, text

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


COMMANDS = (
    commands.cmd("equipment add", "Register an asset (price sensitive).", add_item),
    commands.cmd("equipment list", "List assets by tag.", list_items),
    commands.cmd("equipment show", "Show an asset and its service due date.", show_item),
    commands.cmd("equipment service-history", "Service rows for an asset.", list_service),
    commands.cmd("equipment retire", "Retire an asset permanently.", retire_item),
)
