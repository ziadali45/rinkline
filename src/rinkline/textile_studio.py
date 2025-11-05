"""Textile studio: looms, yarn lots, projects, dye, bookings.

Rules unique to this slice:
- A cloth cannot be wider than its loom, a loom and a member
  cannot be double-booked, and hire fees follow the member tier
  for the exact booked minutes.
- Yarn draws down in whole grams in the same transaction as the
  use or dye batch that spends it, flagging low and depleted
  lots; dye uptake must sit inside the studio range.
- A failed tension inspection sidelines the loom and a passing
  one returns it, so the register matches the studio floor.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, yarn use, dyeing, and
  inspecting are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.textile_studio_domain import (
    BOOKING_SPEC,
    DYE_SPEC,
    FIBRES,
    INSPECTION_SPEC,
    LOOM_KINDS,
    LOOM_SPEC,
    MEMBER_SPEC,
    MEMBER_TIERS,
    PROJECT_SPEC,
    SPECS,
    YARN_SPEC,
    YARN_USE_SPEC,
    basis_points,
    booking_fee_cents,
    booking_minutes,
    dye_ratio_bp,
    dye_within_range,
    grams_from_kg,
    shrinkage_bp,
    tension_passes,
    warp_ends,
    yarn_cost_cents,
    yarn_needed_grams,
)
from rinkline.textile_studio_services import (
    advance_project,
    book_loom,
    bookings_due,
    cancel_booking,
    check_in_booking,
    complete_booking,
    dye_batch,
    inspect_loom,
    loom_position,
    project_position,
    quote_textile,
    restock_yarn,
    textile_summary,
    use_yarn,
)

__all__ = [
    "BOOKING_SPEC",
    "DYE_SPEC",
    "FIBRES",
    "INSPECTION_SPEC",
    "LOOM_KINDS",
    "LOOM_SPEC",
    "MEMBER_SPEC",
    "MEMBER_TIERS",
    "PROJECT_SPEC",
    "SPECS",
    "YARN_SPEC",
    "YARN_USE_SPEC",
    "advance_project",
    "basis_points",
    "book_loom",
    "booking_fee_cents",
    "booking_minutes",
    "bookings_due",
    "cancel_booking",
    "check_in_booking",
    "complete_booking",
    "dye_batch",
    "dye_ratio_bp",
    "dye_within_range",
    "grams_from_kg",
    "inspect_loom",
    "loom_position",
    "project_position",
    "quote_textile",
    "restock_yarn",
    "shrinkage_bp",
    "tension_passes",
    "textile_summary",
    "use_yarn",
    "warp_ends",
    "yarn_cost_cents",
    "yarn_needed_grams",
]

# -- CLI layer -------------------------------------------------------
textile_catalogue = commands.catalogue_of(loom_kinds=LOOM_KINDS, fibres=FIBRES)
textile_quote = commands.calculator(
    quote_textile,
    "width_cm:int",
    "warp_cm:int",
    "sett_per_cm:int",
    "grams_per_metre:int",
    "minutes:int",
)
textile_looms = commands.lister("textile_looms", order="code", filters=("kind", "status"))
textile_loom_add = commands.creator("textile_looms", ("code", "name", "kind", "width_cm", "shafts"))
textile_yarn = commands.lister("textile_yarn_lots", order="code", filters=("fibre", "status"))
textile_yarn_add = commands.creator(
    "textile_yarn_lots",
    ("code", "fibre", "colour", "grams_total", "grams_left", "price_cents_per_100g"),
)
textile_yarn_restock = commands.delegate(restock_yarn, "yarn_lot_id:int", "grams:int")
textile_members = commands.lister("textile_members", order="name", filters=("tier", "status"))
textile_member_add = commands.creator("textile_members", ("name", "tier", "email", "joined_at"))
textile_projects = commands.lister(
    "textile_projects", order="title", filters=("status",), int_filters=("loom_id",)
)
textile_project_add = commands.creator(
    "textile_projects", ("member_id", "loom_id", "title", "width_cm", "warp_cm", "sett_per_cm")
)
textile_project_advance = commands.delegate(advance_project, "project_id:int", "target")
textile_book = commands.delegate(
    book_loom, "loom_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
textile_booking_checkin = commands.delegate(check_in_booking, "booking_id:int")
textile_booking_complete = commands.delegate(complete_booking, "booking_id:int")
textile_booking_cancel = commands.delegate(cancel_booking, "booking_id:int")
textile_bookings = commands.lister(
    "textile_bookings", order="starts_at", filters=("status",), int_filters=("loom_id",)
)
textile_yarn_use = commands.delegate(
    use_yarn, "yarn_lot_id:int", "project_id:int", "used_at:datestr", "grams:int"
)
textile_dye = commands.delegate(
    dye_batch,
    "yarn_lot_id:int",
    "dyed_at:datestr",
    "dyer_name",
    "grams:int",
    "dye_grams:int",
    "shade",
)
textile_inspect = commands.delegate(
    inspect_loom, "loom_id:int", "checked_at:datestr", "checker_name", "tension_bp:int"
)
textile_bookings_due = commands.delegate(bookings_due, "at:date", "within_days:int=90")
textile_loom_position = commands.delegate(loom_position, "loom_id:int")
textile_project_position = commands.delegate(project_position, "project_id:int")
textile_summary_cmd = commands.delegate(textile_summary, "window")

COMMANDS = commands.registry(
    "textile",
    ("catalogue", "Loom kinds and fibres.", textile_catalogue),
    ("quote", "Warp ends, yarn needed, and hire fee.", textile_quote),
    ("looms", "Loom register (manager).", textile_looms),
    ("loom-add", "Add a loom (manager).", textile_loom_add),
    ("yarn", "Yarn lot register (manager).", textile_yarn),
    ("yarn-add", "Add a yarn lot (manager).", textile_yarn_add),
    ("yarn-restock", "Restock a yarn lot (manager).", textile_yarn_restock),
    ("members", "Member register (manager).", textile_members),
    ("member-add", "Register a member (manager).", textile_member_add),
    ("projects", "Project register (manager).", textile_projects),
    ("project-add", "Add a weaving project (manager).", textile_project_add),
    ("project-advance", "Advance a project stage.", textile_project_advance),
    ("book", "Book a loom.", textile_book),
    ("booking-checkin", "Check in a loom booking.", textile_booking_checkin),
    ("booking-complete", "Complete a loom booking.", textile_booking_complete),
    ("booking-cancel", "Cancel a loom booking.", textile_booking_cancel),
    ("bookings", "Booking register (manager).", textile_bookings),
    ("yarn-use", "Use yarn on a project.", textile_yarn_use),
    ("dye", "Dye a yarn quantity.", textile_dye),
    ("inspect", "Inspect loom tension.", textile_inspect),
    ("bookings-due", "Bookings starting soon (manager).", textile_bookings_due),
    ("loom-position", "One loom's projects and bookings (manager).", textile_loom_position),
    ("project-position", "One project's yarn (manager).", textile_project_position),
    ("summary", "Textile summary over a window (manager).", textile_summary_cmd),
)
