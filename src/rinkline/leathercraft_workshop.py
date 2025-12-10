"""Leathercraft workshop: benches, hides, projects, stitching.

Rules unique to this slice:
- Cuts draw hide area decimetre by decimetre in the same
  transaction as the cut that spends it, species must match
  the project, and hides flag low and depleted as panels come
  off toward the scarred edges.
- A project finishes only with passed stitching — density in
  the item's window, gloves fine and sheaths coarse — and dye
  on it; stitch counts and thread lengths are derived from
  the seam, never typed in by hand.
- Strop angles are checked against each tool kind's window; a
  wrong angle damages the edge in the same transaction that
  records it, instead of returning a ruined knife to the roll.
- Waxed thread draws metre by metre from its lot in the
  same transaction as the seam that spends it.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, cutting, stitching,
  dyeing, and stropping are operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.leathercraft_workshop_domain import (
    BENCH_KINDS,
    DYE_COLOURS,
    HIDE_SPECIES,
    ITEM_KINDS,
    LEATHER_SKILLS,
    SPECS,
    TOOL_KINDS,
    angle_sound,
    bench_fee_cents,
    bench_minutes,
    dye_ml,
    hides_needed,
    stitch_count,
    stitch_passed,
    thread_mm,
    usable_dm2,
)
from rinkline.leathercraft_workshop_services import (
    advance_project,
    apply_dye,
    bench_bookings_due,
    bench_position,
    book_bench,
    cancel_bench_booking,
    check_in_bench_booking,
    complete_bench_booking,
    cut_leather,
    leather_summary,
    project_position,
    quote_leather,
    record_stitching,
    restock_hide,
    strop_tool,
    use_thread,
)

__all__ = [
    "BENCH_KINDS",
    "DYE_COLOURS",
    "HIDE_SPECIES",
    "ITEM_KINDS",
    "LEATHER_SKILLS",
    "SPECS",
    "TOOL_KINDS",
    "advance_project",
    "angle_sound",
    "apply_dye",
    "bench_bookings_due",
    "bench_fee_cents",
    "bench_minutes",
    "bench_position",
    "book_bench",
    "cancel_bench_booking",
    "check_in_bench_booking",
    "complete_bench_booking",
    "cut_leather",
    "dye_ml",
    "hides_needed",
    "leather_summary",
    "project_position",
    "quote_leather",
    "record_stitching",
    "restock_hide",
    "stitch_count",
    "stitch_passed",
    "strop_tool",
    "thread_mm",
    "usable_dm2",
    "use_thread",
]

# -- CLI layer -------------------------------------------------------
leather_catalogue = commands.catalogue_of(
    bench_kinds=BENCH_KINDS,
    skills=LEATHER_SKILLS,
    hide_species=HIDE_SPECIES,
    item_kinds=ITEM_KINDS,
    tool_kinds=TOOL_KINDS,
    dye_colours=DYE_COLOURS,
)
leather_quote = commands.calculator(
    quote_leather,
    "species",
    "hide_dm2:int",
    "project_dm2:int",
    "seam_cm:int",
    "stitches_per_cm_x10:int",
    "colour",
    "coats:int",
    "skill",
    "minutes:int",
)
leather_benches = commands.lister("leather_benches", order="code", filters=("kind", "status"))
leather_bench_add = commands.creator("leather_benches", ("code", "name", "kind"))
leather_members = commands.lister("leather_members", order="name", filters=("skill", "status"))
leather_member_add = commands.creator("leather_members", ("name", "skill", "email", "joined_at"))
leather_hides = commands.lister("leather_hides", order="code", filters=("species", "status"))
leather_hide_add = commands.creator(
    "leather_hides",
    (
        "code",
        "species",
        "thickness_mm_x10",
        "area_dm2_total",
        "area_dm2_left",
        "price_cents_per_dm2",
    ),
)
leather_hide_restock = commands.delegate(restock_hide, "hide_id:int", "area_dm2:int")
leather_projects = commands.lister(
    "leather_projects", order="title", filters=("item", "species", "status")
)
leather_project_add = commands.creator(
    "leather_projects", ("member_id", "title", "item", "species", "area_dm2", "seam_cm")
)
leather_project_advance = commands.delegate(advance_project, "project_id:int", "target")
leather_book = commands.delegate(
    book_bench, "bench_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
leather_booking_checkin = commands.delegate(check_in_bench_booking, "booking_id:int")
leather_booking_complete = commands.delegate(complete_bench_booking, "booking_id:int")
leather_booking_cancel = commands.delegate(cancel_bench_booking, "booking_id:int")
leather_bookings = commands.lister(
    "leather_bookings", order="starts_at", filters=("status",), int_filters=("bench_id",)
)
leather_cut = commands.delegate(
    cut_leather, "project_id:int", "hide_id:int", "area_dm2:int", "cut_at:datestr"
)
leather_tools = commands.lister("leather_tools", order="code", filters=("kind", "status"))
leather_tool_add = commands.creator("leather_tools", ("code", "name", "kind"))
leather_strop = commands.delegate(
    strop_tool, "tool_id:int", "stropped_at:datestr", "stropper_name", "angle_degrees:int"
)
leather_stitch = commands.delegate(
    record_stitching,
    "project_id:int",
    "stitched_at:datestr",
    "stitcher_name",
    "seam_cm:int",
    "stitches_per_cm_x10:int",
)
leather_dye = commands.delegate(
    apply_dye, "project_id:int", "colour", "coats:int", "dyed_at:datestr"
)
leather_thread = commands.lister("leather_thread_lots", order="code", filters=("colour", "status"))
leather_thread_add = commands.creator(
    "leather_thread_lots",
    ("code", "colour", "metres_total", "metres_left", "price_cents_per_metre"),
)
leather_thread_use = commands.delegate(
    use_thread, "project_id:int", "thread_lot_id:int", "metres:int", "used_at:datestr"
)
leather_bookings_due = commands.delegate(bench_bookings_due, "at:date", "within_days:int=90")
leather_project_position = commands.delegate(project_position, "project_id:int")
leather_bench_position = commands.delegate(bench_position, "bench_id:int")
leather_summary_cmd = commands.delegate(leather_summary, "window")

COMMANDS = commands.registry(
    "leather",
    ("catalogue", "Bench kinds, species, items, tools.", leather_catalogue),
    ("quote", "Usable area, hides, stitches, dye, fee.", leather_quote),
    ("benches", "Bench register (manager).", leather_benches),
    ("bench-add", "Add a bench (manager).", leather_bench_add),
    ("members", "Member register (manager).", leather_members),
    ("member-add", "Register a member (manager).", leather_member_add),
    ("hides", "Hide register (manager).", leather_hides),
    ("hide-add", "Add a hide (manager).", leather_hide_add),
    ("hide-restock", "Return area to a hide.", leather_hide_restock),
    ("projects", "Project register (manager).", leather_projects),
    ("project-add", "Add a project (manager).", leather_project_add),
    ("project-advance", "Advance a project stage.", leather_project_advance),
    ("book", "Book a bench.", leather_book),
    ("booking-checkin", "Check in a bench booking.", leather_booking_checkin),
    ("booking-complete", "Complete a bench booking.", leather_booking_complete),
    ("booking-cancel", "Cancel a bench booking.", leather_booking_cancel),
    ("bookings", "Booking register (manager).", leather_bookings),
    ("cut", "Cut panels from a hide.", leather_cut),
    ("tools", "Tool register (manager).", leather_tools),
    ("tool-add", "Add a tool (manager).", leather_tool_add),
    ("strop", "Strop a tool edge.", leather_strop),
    ("stitch", "Record stitching on a project.", leather_stitch),
    ("dye", "Dye a project.", leather_dye),
    ("thread", "Thread lot register (manager).", leather_thread),
    ("thread-add", "Add a thread lot (manager).", leather_thread_add),
    ("thread-use", "Draw thread for a seam.", leather_thread_use),
    ("bookings-due", "Bookings starting soon (manager).", leather_bookings_due),
    ("project-position", "One project's position (manager).", leather_project_position),
    ("bench-position", "One bench's bookings (manager).", leather_bench_position),
    ("summary", "Leather summary over a window (manager).", leather_summary_cmd),
)
