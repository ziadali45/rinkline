"""Jumbotron: LED boards, sponsor spots, faults, and readings.

Rules unique to this slice:
- A board is a pixel face with a brightness rating in nits and
  a colour calibration that lapses after an exact number of
  days; a show that ends past calibration cannot be scheduled.
- Sponsor spots are capped at a quarter of a show's seconds,
  priced per second in exact cents, and the cap is enforced in
  the creating transaction, not at invoicing time.
- Dead pixels are a share of the panel in basis points; past
  the floor the fault sidelines the board in the same
  transaction, and brightness readings store a computed verdict
  against the board's own rating.
- Sponsor names and spot money are sensitive: registers,
  positions, and the summary need a manager. Fault reports and
  readings are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.jumbotron_services import (
    BOARD_SPEC,
    CALIBRATION_VALID_DAYS,
    CONTENT_KINDS,
    DEAD_PIXEL_FLOOR_BASIS_POINTS,
    FAULT_KINDS,
    FAULT_SPEC,
    MAX_SPOT_SECONDS,
    READING_SPEC,
    SHOW_SPEC,
    SHOW_STATUSES,
    SPECS,
    SPONSOR_CAP_BASIS_POINTS,
    SPOT_SPEC,
    board_position,
    book_spot,
    calibration_due_list,
    calibration_valid_until,
    dead_pixel_basis_points,
    jumbotron_summary,
    panel_pixels,
    quote_spot,
    record_reading,
    report_fault,
    sponsor_seconds_cap,
    spot_price_cents,
    watts_from_kw,
)

__all__ = (
    "BOARD_SPEC",
    "CALIBRATION_VALID_DAYS",
    "COMMANDS",
    "CONTENT_KINDS",
    "DEAD_PIXEL_FLOOR_BASIS_POINTS",
    "FAULT_KINDS",
    "FAULT_SPEC",
    "MAX_SPOT_SECONDS",
    "READING_SPEC",
    "SHOW_SPEC",
    "SHOW_STATUSES",
    "SPECS",
    "SPONSOR_CAP_BASIS_POINTS",
    "SPOT_SPEC",
    "board_add",
    "board_position",
    "boards",
    "book_spot",
    "calibration_due",
    "calibration_due_list",
    "calibration_valid_until",
    "catalogue",
    "dead_pixel_basis_points",
    "fault",
    "fault_repair",
    "faults",
    "jumbotron_summary",
    "panel_pixels",
    "position",
    "quote",
    "quote_spot",
    "reading",
    "record_reading",
    "report_fault",
    "show_add",
    "show_cancel",
    "show_play",
    "shows",
    "sponsor_seconds_cap",
    "spot",
    "spot_cancel",
    "spot_price_cents",
    "spots",
    "summary",
    "watts_from_kw",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    content_kinds=CONTENT_KINDS,
    fault_kinds=FAULT_KINDS,
    calibration_valid_days=CALIBRATION_VALID_DAYS,
    max_spot_seconds=MAX_SPOT_SECONDS,
)
quote = commands.calculator(
    quote_spot, "rate_cents_per_second:int", "seconds:int", "show_seconds:int"
)
boards = commands.lister("jumbotron_boards", order="label", filters=("status",))
board_add = commands.creator(
    "jumbotron_boards",
    (
        "label",
        "width_px",
        "height_px",
        "pitch_tenths_mm",
        "brightness_nits",
        "power_watts",
        "calibrated_at",
    ),
)
shows = commands.lister("jumbotron_shows", order="starts_at", filters=("status",))
show_add = commands.creator("jumbotron_shows", ("board_id", "title", "starts_at", "ends_at"))
show_play = commands.transitioner("jumbotron_shows", "played")
show_cancel = commands.transitioner("jumbotron_shows", "cancelled")
spot = commands.delegate(
    book_spot,
    "show_id:int",
    "kind",
    "sponsor_name?",
    "sponsor_email?",
    "seconds:int",
    "rate_cents_per_second:int",
)
spots = commands.lister(
    "jumbotron_spots", order="id", filters=("kind", "status"), int_filters=("show_id",)
)
spot_cancel = commands.transitioner("jumbotron_spots", "cancelled")
fault = commands.delegate(
    report_fault, "board_id:int", "kind", "dead_pixels:int", "reported_at:datestr", "@actor"
)
faults = commands.lister(
    "jumbotron_faults", order="reported_at", filters=("kind", "status"), int_filters=("board_id",)
)
fault_repair = commands.transitioner("jumbotron_faults", "repaired")
reading = commands.delegate(
    record_reading, "board_id:int", "read_at:datestr", "brightness_nits:int", "@actor"
)
calibration_due = commands.delegate(calibration_due_list, "at:date")
position = commands.delegate(board_position, "board_id:int")
summary = commands.delegate(jumbotron_summary, "window")

COMMANDS = commands.registry(
    "jumbotron",
    ("catalogue", "Content and fault kinds, calibration.", catalogue),
    ("quote", "Spot money and sponsor cap.", quote),
    ("boards", "Board register (manager).", boards),
    ("board-add", "Add an LED board (manager).", board_add),
    ("shows", "Show register (manager).", shows),
    ("show-add", "Schedule a board show (manager).", show_add),
    ("show-play", "Mark a show played.", show_play),
    ("show-cancel", "Cancel a show (manager).", show_cancel),
    ("spot", "Book a content spot (manager).", spot),
    ("spots", "Spot register (manager).", spots),
    ("spot-cancel", "Cancel a spot (manager).", spot_cancel),
    ("fault", "Report a board fault.", fault),
    ("faults", "Fault register (manager).", faults),
    ("fault-repair", "Mark a fault repaired.", fault_repair),
    ("reading", "Record a brightness reading.", reading),
    ("calibration-due", "Boards past calibration (manager).", calibration_due),
    ("position", "One board's shows and money (manager).", position),
    ("summary", "Jumbotron summary over a window (manager).", summary),
)
