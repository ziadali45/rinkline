"""Signage: wayfinding, safety signs, and legibility.

Rules unique to this slice:
- A sign is legible only if its letter height suits its viewing
  distance: at least 1 mm of cap height per 4 metres is the
  house rule, computed exactly. A sign recorded under that ratio
  is flagged illegible at audit, not passed on opinion.
- Safety signs carry inspection intervals by kind: fire exit and
  first aid monthly, hazard quarterly, general wayfinding
  yearly. Overdue signs are listed against an explicit date,
  and a sign never inspected is overdue with no date invented.
- A damaged safety sign is a defect with a remedy clock; a
  missing fire exit sign is critical and its clock is days, not
  weeks. The remedy deadline is computed from kind and
  condition in one place, so the order due date and the summary
  cannot disagree about urgency.
- Replacement cost is quoted from sign area and material rate in
  exact cents, so the sign budget is arithmetic. A replacement
  order stores that computed quote and refuses a typed figure
  that differs, because the quote is the approval.
- An order received after its due date is recorded late with
  exact days; receiving an order returns a damaged or missing
  sign to place in the same transaction.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Sign locations are viewer-safe. Inspections need an operator;
  the register, orders, and summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.signage_services import (
    CRITICAL_KINDS,
    DEFAULT_INSPECT_DAYS,
    INSPECT_DAYS,
    INSPECTION_SPEC,
    MATERIAL_RATES_CENTS_M2,
    MM_PER_METRE,
    ORDER_SPEC,
    SIGN_KINDS,
    SIGN_SPEC,
    SPECS,
    inspect_interval_days,
    inspect_sign,
    is_legible,
    overdue_signs,
    receive_order,
    remedy_days,
    replacement_cents,
    required_cap_height_mm,
    sign_quote,
    signage_summary,
)
from rinkline.store import Record

__all__ = [
    "COMMANDS",
    "CRITICAL_KINDS",
    "DEFAULT_INSPECT_DAYS",
    "INSPECTION_SPEC",
    "INSPECT_DAYS",
    "MATERIAL_RATES_CENTS_M2",
    "MM_PER_METRE",
    "ORDER_SPEC",
    "SIGN_KINDS",
    "SIGN_SPEC",
    "SPECS",
    "inspect_interval_days",
    "inspect_sign",
    "is_legible",
    "overdue_signs",
    "receive_order",
    "remedy_days",
    "replacement_cents",
    "required_cap_height_mm",
    "sign_quote",
    "signage_summary",
]

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    kinds=SIGN_KINDS,
    materials=sorted(MATERIAL_RATES_CENTS_M2),
    mm_per_metre=MM_PER_METRE,
    inspect_days=dict(INSPECT_DAYS),
)
add_sign = commands.creator(
    "signs",
    (
        "code",
        "kind",
        "location",
        "material",
        "cap_height_mm",
        "viewing_distance_m",
        "area_m2_tenths",
    ),
)
list_signs = commands.lister("signs", order="code", filters=("kind", "status"))
add_order = commands.creator(
    "sign_orders", ("sign_id", "ordered_at", "supplier", "quoted_cents", "due_at")
)
list_orders = commands.lister(
    "sign_orders", order="due_at", filters=("status",), int_filters=("sign_id",)
)
restore = commands.dated_transitioner("signs", "in_place")


@commands.options("sign_id", "inspected_at", "condition")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a sign; damage and illegibility are flagged exactly."""
    commands.require_date(args, "inspected_at")
    return inspect_sign(
        ctx.store,
        commands.require_int(args, "sign_id"),
        args["inspected_at"],
        commands.require(args, "condition"),
        ctx.actor.name,
    )


@commands.options("sign_id")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    """Replacement quote and legibility for one sign."""
    return sign_quote(ctx.store, commands.require_int(args, "sign_id"))


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Signs past their inspection interval, explicit date."""
    return overdue_signs(ctx.store, commands.require_date(args, "at"))


@commands.options("id", "received_at")
def receive(ctx: commands.Context, args: commands.Args) -> Record:
    """Receive a replacement sign order (manager)."""
    commands.require_date(args, "received_at")
    return receive_order(ctx.store, commands.require_int(args, "id"), args["received_at"])


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Sign condition and replacement liability (manager)."""
    start, end = commands.date_window(args)
    return signage_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "signage",
    ("catalogue", "Kinds and legibility rule.", catalogue),
    ("signs", "List signs.", list_signs),
    ("quote", "Replacement quote for a sign.", quote),
    ("add", "Add a sign (manager).", add_sign),
    ("inspect", "Inspect a sign.", inspect),
    ("restore", "Restore a sign (manager).", restore),
    ("overdue", "Signs past inspection.", overdue),
    ("order-add", "Order a replacement (manager).", add_order),
    ("orders", "List replacement orders (manager).", list_orders),
    ("order-receive", "Receive a replacement (manager).", receive),
    ("summary", "Signage summary (manager).", summary),
)
