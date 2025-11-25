"""Printmaking studio: presses, plates, editions, impressions.

Rules unique to this slice:
- An edition cannot outrun its plate: size plus artist proofs
  must sit inside the technique's impression life, drypoint
  shortest of all. Impressions number in sequence, good ones
  cap at the edition size, and pulling the last sells out.
- Impression prices step up as the edition thins: the first
  half at base, then five percent of base per later tenth.
- Every impression draws one paper sheet that must leave a
  handling margin round the plate, and ink grams derived from
  plate area and coverage; lots flag low and depleted live.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, printing, restocking
  paper and ink, and inspecting are operator work; catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.printmaking_studio_domain import (
    PRESS_KINDS,
    SPECS,
    TECHNIQUES,
    TIERS,
    booking_fee_cents,
    booking_minutes,
    impression_price_cents,
    ink_grams,
    paper_sheets_needed,
    plate_life,
    sheet_fits_plate,
)
from rinkline.printmaking_studio_services import (
    book_press,
    bookings_due,
    cancel_booking,
    check_in_booking,
    close_edition,
    complete_booking,
    edition_position,
    inspect_press,
    open_edition,
    press_position,
    print_impression,
    printmaking_summary,
    quote_printmaking,
    restock_ink,
    restock_paper,
)

__all__ = [
    "PRESS_KINDS",
    "SPECS",
    "TECHNIQUES",
    "TIERS",
    "book_press",
    "booking_fee_cents",
    "booking_minutes",
    "bookings_due",
    "cancel_booking",
    "check_in_booking",
    "close_edition",
    "complete_booking",
    "edition_position",
    "impression_price_cents",
    "ink_grams",
    "inspect_press",
    "open_edition",
    "paper_sheets_needed",
    "plate_life",
    "press_position",
    "print_impression",
    "printmaking_summary",
    "quote_printmaking",
    "restock_ink",
    "restock_paper",
    "sheet_fits_plate",
]

# -- CLI layer -------------------------------------------------------
print_catalogue = commands.catalogue_of(press_kinds=PRESS_KINDS, techniques=TECHNIQUES, tiers=TIERS)
print_quote = commands.calculator(
    quote_printmaking,
    "edition_size:int",
    "base_price_cents:int",
    "width_mm:int",
    "height_mm:int",
    "coverage_bp:int",
)
print_presses = commands.lister("print_presses", order="code", filters=("kind", "status"))
print_press_add = commands.creator(
    "print_presses", ("code", "name", "kind", "bed_width_mm", "bed_length_mm")
)
print_members = commands.lister("print_members", order="name", filters=("tier", "status"))
print_member_add = commands.creator("print_members", ("name", "email", "tier", "joined_at"))
print_plates = commands.lister("print_plates", order="title", filters=("technique", "status"))
print_plate_add = commands.creator(
    "print_plates", ("member_id", "title", "technique", "width_mm", "height_mm")
)
print_editions = commands.lister("print_editions", order="started_at", filters=("status",))
print_edition_open = commands.delegate(
    open_edition,
    "plate_id:int",
    "edition_size:int",
    "artist_proofs:int",
    "base_price_cents:int",
    "started_at:datestr",
)
print_edition_close = commands.delegate(close_edition, "edition_id:int")
print_paper = commands.lister("print_paper_lots", order="code", filters=("status",))
print_paper_add = commands.creator(
    "print_paper_lots",
    (
        "code",
        "paper_name",
        "sheets_total",
        "sheets_left",
        "sheet_width_mm",
        "sheet_height_mm",
        "price_cents_per_sheet",
    ),
)
print_paper_restock = commands.delegate(restock_paper, "paper_lot_id:int", "sheets:int")
print_ink = commands.lister("print_ink_lots", order="code", filters=("status",))
print_ink_add = commands.creator(
    "print_ink_lots", ("code", "colour", "grams_total", "grams_left", "price_cents_per_100g")
)
print_ink_restock = commands.delegate(restock_ink, "ink_lot_id:int", "grams:int")
print_book = commands.delegate(
    book_press, "press_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
print_booking_checkin = commands.delegate(check_in_booking, "booking_id:int")
print_booking_complete = commands.delegate(complete_booking, "booking_id:int")
print_booking_cancel = commands.delegate(cancel_booking, "booking_id:int")
print_bookings = commands.lister(
    "print_bookings", order="starts_at", filters=("status",), int_filters=("press_id",)
)
print_impression_cmd = commands.delegate(
    print_impression,
    "edition_id:int",
    "paper_lot_id:int",
    "ink_lot_id:int",
    "printed_at:datestr",
    "printer_name",
    "quality",
    "coverage_bp:int",
)
print_inspect = commands.delegate(
    inspect_press, "press_id:int", "checked_at:datestr", "checker_name", "pressure_bp:int"
)
print_bookings_due = commands.delegate(bookings_due, "at:date", "within_days:int=90")
print_edition_position = commands.delegate(edition_position, "edition_id:int")
print_press_position = commands.delegate(press_position, "press_id:int")
print_summary_cmd = commands.delegate(printmaking_summary, "window")

COMMANDS = commands.registry(
    "printmaking",
    ("catalogue", "Press kinds, techniques, and tiers.", print_catalogue),
    ("quote", "Edition revenue, paper, and ink.", print_quote),
    ("presses", "Press register (manager).", print_presses),
    ("press-add", "Add a press (manager).", print_press_add),
    ("members", "Member register (manager).", print_members),
    ("member-add", "Register a member (manager).", print_member_add),
    ("plates", "Plate register (manager).", print_plates),
    ("plate-add", "Add a plate (manager).", print_plate_add),
    ("editions", "Edition register (manager).", print_editions),
    ("edition-open", "Open an edition on a plate.", print_edition_open),
    ("edition-close", "Close an edition early.", print_edition_close),
    ("paper", "Paper lot register (manager).", print_paper),
    ("paper-add", "Add a paper lot (manager).", print_paper_add),
    ("paper-restock", "Restock a paper lot.", print_paper_restock),
    ("ink", "Ink lot register (manager).", print_ink),
    ("ink-add", "Add an ink lot (manager).", print_ink_add),
    ("ink-restock", "Restock an ink lot.", print_ink_restock),
    ("book", "Book a press.", print_book),
    ("booking-checkin", "Check in a press booking.", print_booking_checkin),
    ("booking-complete", "Complete a press booking.", print_booking_complete),
    ("booking-cancel", "Cancel a press booking.", print_booking_cancel),
    ("bookings", "Booking register (manager).", print_bookings),
    ("impression", "Pull one impression.", print_impression_cmd),
    ("inspect", "Inspect press pressure.", print_inspect),
    ("bookings-due", "Bookings starting soon (manager).", print_bookings_due),
    ("edition-position", "One edition's counts (manager).", print_edition_position),
    ("press-position", "One press's bookings (manager).", print_press_position),
    ("summary", "Printmaking summary over a window (manager).", print_summary_cmd),
)
