"""Woodwork shop: benches, timber lots, projects, and finishes.

Rules unique to this slice:
- Timber draws down board by board in the same transaction as
  the use that spends it, species must match the project, and
  lots flag low and depleted as the stack thins.
- A project mills only when its latest moisture reading sits
  in the workable band, and completes only with a finish on
  it; finish volume derives from area, coats, and coverage.
- Honing angles are checked against the tool kind's range; a
  wrong angle quarantines the tool for regrinding instead of
  returning it to the rack to tear the next board.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, timber use,
  sharpening, moisture, and finishing are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.woodwork_shop_domain import (
    BENCH_TYPES,
    FINISHES,
    SKILLS,
    SPECIES,
    SPECS,
    TOOL_KINDS,
    angle_ok,
    board_feet_x100,
    boards_needed,
    booking_fee_cents,
    booking_minutes,
    finish_ml,
    moisture_ready,
)
from rinkline.woodwork_shop_services import (
    advance_project,
    apply_finish,
    bench_position,
    book_bench,
    bookings_due,
    cancel_booking,
    check_in_booking,
    complete_booking,
    project_position,
    quote_woodwork,
    record_moisture,
    restock_timber,
    sharpen_tool,
    use_timber,
    woodwork_summary,
)

__all__ = [
    "BENCH_TYPES",
    "FINISHES",
    "SKILLS",
    "SPECIES",
    "SPECS",
    "TOOL_KINDS",
    "advance_project",
    "angle_ok",
    "apply_finish",
    "bench_position",
    "board_feet_x100",
    "boards_needed",
    "book_bench",
    "booking_fee_cents",
    "booking_minutes",
    "bookings_due",
    "cancel_booking",
    "check_in_booking",
    "complete_booking",
    "finish_ml",
    "moisture_ready",
    "project_position",
    "quote_woodwork",
    "record_moisture",
    "restock_timber",
    "sharpen_tool",
    "use_timber",
    "woodwork_summary",
]

# -- CLI layer -------------------------------------------------------
woodwork_catalogue = commands.catalogue_of(
    bench_types=BENCH_TYPES,
    skills=SKILLS,
    species=SPECIES,
    tool_kinds=TOOL_KINDS,
    finishes=FINISHES,
)
woodwork_quote = commands.calculator(
    quote_woodwork,
    "length_mm:int",
    "width_mm:int",
    "thickness_mm:int",
    "board_length_mm:int",
    "board_width_mm:int",
    "board_thickness_mm:int",
    "skill",
    "minutes:int",
)
woodwork_benches = commands.lister(
    "woodwork_benches", order="code", filters=("bench_type", "status")
)
woodwork_bench_add = commands.creator(
    "woodwork_benches", ("code", "name", "bench_type", "vice_count")
)
woodwork_members = commands.lister("woodwork_members", order="name", filters=("skill", "status"))
woodwork_member_add = commands.creator("woodwork_members", ("name", "skill", "email", "joined_at"))
woodwork_timber = commands.lister(
    "woodwork_timber_lots", order="code", filters=("species", "status")
)
woodwork_timber_add = commands.creator(
    "woodwork_timber_lots",
    (
        "code",
        "species",
        "length_mm",
        "width_mm",
        "thickness_mm",
        "boards_total",
        "boards_left",
        "price_cents_per_board",
    ),
)
woodwork_timber_restock = commands.delegate(restock_timber, "timber_lot_id:int", "boards:int")
woodwork_projects = commands.lister(
    "woodwork_projects", order="title", filters=("species", "status")
)
woodwork_project_add = commands.creator(
    "woodwork_projects",
    ("member_id", "title", "species", "length_mm", "width_mm", "thickness_mm"),
)
woodwork_project_advance = commands.delegate(advance_project, "project_id:int", "target")
woodwork_book = commands.delegate(
    book_bench, "bench_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
woodwork_booking_checkin = commands.delegate(check_in_booking, "booking_id:int")
woodwork_booking_complete = commands.delegate(complete_booking, "booking_id:int")
woodwork_booking_cancel = commands.delegate(cancel_booking, "booking_id:int")
woodwork_bookings = commands.lister(
    "woodwork_bookings", order="starts_at", filters=("status",), int_filters=("bench_id",)
)
woodwork_timber_use = commands.delegate(
    use_timber, "project_id:int", "timber_lot_id:int", "boards:int", "used_at:datestr"
)
woodwork_tools = commands.lister("woodwork_tools", order="code", filters=("kind", "status"))
woodwork_tool_add = commands.creator("woodwork_tools", ("code", "name", "kind"))
woodwork_sharpen = commands.delegate(
    sharpen_tool, "tool_id:int", "sharpened_at:datestr", "sharpener_name", "angle_degrees:int"
)
woodwork_moisture = commands.delegate(
    record_moisture, "project_id:int", "measured_at:datestr", "moisture_bp:int"
)
woodwork_finish = commands.delegate(
    apply_finish, "project_id:int", "finish", "coats:int", "applied_at:datestr"
)
woodwork_bookings_due = commands.delegate(bookings_due, "at:date", "within_days:int=90")
woodwork_project_position = commands.delegate(project_position, "project_id:int")
woodwork_bench_position = commands.delegate(bench_position, "bench_id:int")
woodwork_summary_cmd = commands.delegate(woodwork_summary, "window")

COMMANDS = commands.registry(
    "woodwork",
    ("catalogue", "Bench types, species, tools, finishes.", woodwork_catalogue),
    ("quote", "Board feet, boards needed, bench fee.", woodwork_quote),
    ("benches", "Bench register (manager).", woodwork_benches),
    ("bench-add", "Add a bench (manager).", woodwork_bench_add),
    ("members", "Member register (manager).", woodwork_members),
    ("member-add", "Register a member (manager).", woodwork_member_add),
    ("timber", "Timber lot register (manager).", woodwork_timber),
    ("timber-add", "Add a timber lot (manager).", woodwork_timber_add),
    ("timber-restock", "Restock a timber lot.", woodwork_timber_restock),
    ("projects", "Project register (manager).", woodwork_projects),
    ("project-add", "Add a project (manager).", woodwork_project_add),
    ("project-advance", "Advance a project stage.", woodwork_project_advance),
    ("book", "Book a bench.", woodwork_book),
    ("booking-checkin", "Check in a bench booking.", woodwork_booking_checkin),
    ("booking-complete", "Complete a bench booking.", woodwork_booking_complete),
    ("booking-cancel", "Cancel a bench booking.", woodwork_booking_cancel),
    ("bookings", "Booking register (manager).", woodwork_bookings),
    ("timber-use", "Draw boards for a project.", woodwork_timber_use),
    ("tools", "Tool register (manager).", woodwork_tools),
    ("tool-add", "Add a tool (manager).", woodwork_tool_add),
    ("sharpen", "Hone a tool at a checked angle.", woodwork_sharpen),
    ("moisture", "Record a moisture reading.", woodwork_moisture),
    ("finish", "Apply a finish to a project.", woodwork_finish),
    ("bookings-due", "Bookings starting soon (manager).", woodwork_bookings_due),
    ("project-position", "One project's position (manager).", woodwork_project_position),
    ("bench-position", "One bench's bookings (manager).", woodwork_bench_position),
    ("summary", "Woodwork summary over a window (manager).", woodwork_summary_cmd),
)
