"""Glassblowing studio: furnaces, batches, pieces, annealing.

Rules unique to this slice:
- Gathers draw molten glass gram by gram in the same
  transaction as the gather that spends it, batch colour must
  match the piece, and batches flag low and depleted as the
  melt thins toward the crucible floor.
- A piece finishes only after a passed annealing run — soak
  long enough for its wall and cooling slow enough for its
  kind — and only when gathered weight lands within a quarter
  of target, so stressed or misshapen work stays unfinished.
- Tool walls are measured against each kind's minimum; a thin
  blowpipe is sidelined in the same transaction that records
  the measurement, before it overheats the next pair of hands.
- Frit rolls draw their lot down gram by gram with colour
  matched to the piece, flagging low as the jar empties.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, gathering,
  annealing, and inspection are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.glassblowing_studio_domain import (
    COLOURS,
    FURNACE_KINDS,
    GLASS_SKILLS,
    PIECE_KINDS,
    SPECS,
    TOOL_KINDS,
    anneal_passed,
    cooling_hours,
    cullet_share_bp,
    furnace_fee_cents,
    furnace_minutes,
    gather_cost_cents,
    soak_minutes,
    wall_sound,
    weight_variance_bp,
)
from rinkline.glassblowing_studio_services import (
    advance_piece,
    batch_position,
    book_furnace,
    cancel_furnace_booking,
    check_in_furnace_booking,
    complete_furnace_booking,
    furnace_bookings_due,
    furnace_position,
    gather_glass,
    glass_summary,
    inspect_tool,
    piece_position,
    quote_glass,
    record_annealing,
    restock_batch,
    use_frit,
)

__all__ = [
    "COLOURS",
    "FURNACE_KINDS",
    "GLASS_SKILLS",
    "PIECE_KINDS",
    "SPECS",
    "TOOL_KINDS",
    "advance_piece",
    "anneal_passed",
    "batch_position",
    "book_furnace",
    "cancel_furnace_booking",
    "check_in_furnace_booking",
    "complete_furnace_booking",
    "cooling_hours",
    "cullet_share_bp",
    "furnace_bookings_due",
    "furnace_fee_cents",
    "furnace_minutes",
    "furnace_position",
    "gather_cost_cents",
    "gather_glass",
    "glass_summary",
    "inspect_tool",
    "piece_position",
    "quote_glass",
    "record_annealing",
    "restock_batch",
    "soak_minutes",
    "use_frit",
    "wall_sound",
    "weight_variance_bp",
]

# -- CLI layer -------------------------------------------------------
glassblowing_catalogue = commands.catalogue_of(
    furnace_kinds=FURNACE_KINDS,
    skills=GLASS_SKILLS,
    colours=COLOURS,
    piece_kinds=PIECE_KINDS,
    tool_kinds=TOOL_KINDS,
)
glassblowing_quote = commands.calculator(
    quote_glass,
    "kind",
    "thickness_mm:int",
    "target_grams:int",
    "price_cents_per_kg:int",
    "skill",
    "furnace_kind",
    "capacity_kg:int",
    "minutes:int",
)
glassblowing_furnaces = commands.lister("glass_furnaces", order="code", filters=("kind", "status"))
glassblowing_furnace_add = commands.creator(
    "glass_furnaces", ("code", "name", "kind", "capacity_kg")
)
glassblowing_members = commands.lister("glass_members", order="name", filters=("skill", "status"))
glassblowing_member_add = commands.creator("glass_members", ("name", "skill", "email", "joined_at"))
glassblowing_batches = commands.lister("glass_batches", order="code", filters=("colour", "status"))
glassblowing_batch_add = commands.creator(
    "glass_batches",
    (
        "code",
        "colour",
        "grams_total",
        "grams_left",
        "cullet_grams",
        "price_cents_per_kg",
    ),
)
glassblowing_batch_restock = commands.delegate(restock_batch, "batch_id:int", "grams:int")
glassblowing_pieces = commands.lister(
    "glass_pieces", order="title", filters=("kind", "colour", "status")
)
glassblowing_piece_add = commands.creator(
    "glass_pieces",
    ("member_id", "title", "kind", "colour", "target_grams", "thickness_mm"),
)
glassblowing_piece_advance = commands.delegate(advance_piece, "piece_id:int", "target")
glassblowing_book = commands.delegate(
    book_furnace, "furnace_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
glassblowing_booking_checkin = commands.delegate(check_in_furnace_booking, "booking_id:int")
glassblowing_booking_complete = commands.delegate(complete_furnace_booking, "booking_id:int")
glassblowing_booking_cancel = commands.delegate(cancel_furnace_booking, "booking_id:int")
glassblowing_bookings = commands.lister(
    "glass_bookings", order="starts_at", filters=("status",), int_filters=("furnace_id",)
)
glassblowing_gather = commands.delegate(
    gather_glass, "piece_id:int", "batch_id:int", "grams:int", "gathered_at:datestr"
)
glassblowing_tools = commands.lister("glass_tools", order="code", filters=("kind", "status"))
glassblowing_tool_add = commands.creator("glass_tools", ("code", "name", "kind"))
glassblowing_inspect = commands.delegate(
    inspect_tool, "tool_id:int", "checked_at:datestr", "checker_name", "wall_mm_x10:int"
)
glassblowing_anneal = commands.delegate(
    record_annealing,
    "piece_id:int",
    "started_at:datestr",
    "annealer_name",
    "soak:int",
    "cooling_rate_c_per_hour:int",
)
glassblowing_frit = commands.lister("glass_frit_lots", order="code", filters=("colour", "status"))
glassblowing_frit_add = commands.creator(
    "glass_frit_lots",
    ("code", "colour", "grams_total", "grams_left", "price_cents_per_kg"),
)
glassblowing_frit_use = commands.delegate(
    use_frit, "piece_id:int", "frit_lot_id:int", "grams:int", "used_at:datestr"
)
glassblowing_bookings_due = commands.delegate(furnace_bookings_due, "at:date", "within_days:int=90")
glassblowing_piece_position = commands.delegate(piece_position, "piece_id:int")
glassblowing_furnace_position = commands.delegate(furnace_position, "furnace_id:int")
glassblowing_batch_position = commands.delegate(batch_position, "batch_id:int")
glassblowing_summary_cmd = commands.delegate(glass_summary, "window")

COMMANDS = commands.registry(
    "glassblowing",
    ("catalogue", "Furnace kinds, colours, pieces, tools.", glassblowing_catalogue),
    ("quote", "Soak, cooling, gather cost, booking fee.", glassblowing_quote),
    ("furnaces", "Furnace register (manager).", glassblowing_furnaces),
    ("furnace-add", "Add a furnace (manager).", glassblowing_furnace_add),
    ("members", "Member register (manager).", glassblowing_members),
    ("member-add", "Register a member (manager).", glassblowing_member_add),
    ("batches", "Glass batch register (manager).", glassblowing_batches),
    ("batch-add", "Add a glass batch (manager).", glassblowing_batch_add),
    ("batch-restock", "Melt more glass into a batch.", glassblowing_batch_restock),
    ("pieces", "Piece register (manager).", glassblowing_pieces),
    ("piece-add", "Add a piece (manager).", glassblowing_piece_add),
    ("piece-advance", "Advance a piece stage.", glassblowing_piece_advance),
    ("book", "Book furnace time.", glassblowing_book),
    ("booking-checkin", "Check in a furnace booking.", glassblowing_booking_checkin),
    ("booking-complete", "Complete a furnace booking.", glassblowing_booking_complete),
    ("booking-cancel", "Cancel a furnace booking.", glassblowing_booking_cancel),
    ("bookings", "Booking register (manager).", glassblowing_bookings),
    ("gather", "Gather molten glass for a piece.", glassblowing_gather),
    ("tools", "Tool register (manager).", glassblowing_tools),
    ("tool-add", "Add a tool (manager).", glassblowing_tool_add),
    ("inspect", "Measure a tool wall.", glassblowing_inspect),
    ("anneal", "Record an annealing run.", glassblowing_anneal),
    ("frit", "Frit lot register (manager).", glassblowing_frit),
    ("frit-add", "Add a frit lot (manager).", glassblowing_frit_add),
    ("frit-use", "Roll a gather in frit.", glassblowing_frit_use),
    ("bookings-due", "Bookings starting soon (manager).", glassblowing_bookings_due),
    ("piece-position", "One piece's position (manager).", glassblowing_piece_position),
    ("furnace-position", "One furnace's bookings (manager).", glassblowing_furnace_position),
    ("batch-position", "One batch's stock (manager).", glassblowing_batch_position),
    ("summary", "Glassblowing summary over a window (manager).", glassblowing_summary_cmd),
)
