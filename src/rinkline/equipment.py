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

from rinkline import commands
from rinkline.equipment_inspections import CATEGORIES, service_due_at
from rinkline.equipment_services import (
    DISPOSAL_METHODS,
    DISPOSAL_SPEC,
    ITEM_SPEC,
    SERVICE_SPEC,
    SPECS,
    WARRANTY_SPEC,
    add_warranty,
    claim_warranty,
    dispose_asset,
    warranties_expiring,
)
from rinkline.store import Record

__all__ = (
    "COMMANDS",
    "DISPOSAL_METHODS",
    "DISPOSAL_SPEC",
    "ITEM_SPEC",
    "SERVICE_SPEC",
    "SPECS",
    "WARRANTY_SPEC",
    "_enrich_item",
    "add_item",
    "add_warranty",
    "claim_warranty",
    "dispose",
    "dispose_asset",
    "list_disposals",
    "list_items",
    "list_service",
    "list_warranties",
    "retire_item",
    "show_item",
    "warranties_expiring",
    "warranties_expiring_cmd",
    "warranty_add",
    "warranty_claim",
)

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


warranty_add = commands.delegate(
    add_warranty,
    "equipment_id:int",
    "supplier",
    "starts_at",
    "expires_at",
    "coverage",
    "claim_limit_cents:int",
)


warranty_claim = commands.delegate(claim_warranty, "id:int", "at:date")


warranties_expiring_cmd = commands.delegate(warranties_expiring, "at:date", "within_days:int=30")


dispose = commands.delegate(
    dispose_asset,
    "equipment_id:int",
    "disposed_at",
    "method",
    "proceeds_cents:int=0",
    "@actor",
    "buyer_name?",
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
