"""Archives: memorabilia, digitisation, and storage conditions.

Rules unique to this slice:
- Every item has a provenance line and a storage box; an item
  without provenance is a rumour, and the register refuses it.
- Paper and photographs store at 16-20 C and 35-55% relative
  humidity. A storage reading outside the band is recorded as a
  breach with the excursion stated, because pretending the
  dehumidifier worked helps nobody.
- Digitisation is priced per page in exact cents by format, and
  a batch's page count must match the items scanned: a batch
  claiming more pages than its items hold is refused.
- Loans to exhibitions need a return date within six months and
  an insurance value carried from the item record.
- Donor names and valuations are manager-only; the catalogue of
  formats and bands is public.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.archives_services import (
    FORMATS,
    HUMIDITY_MAX_PCT,
    HUMIDITY_MIN_PCT,
    ITEM_SPEC,
    LOAN_SPEC,
    MAX_LOAN_DAYS,
    READING_SPEC,
    SCAN_CENTS_PER_PAGE,
    SCAN_SPEC,
    SPECS,
    TEMP_MAX_TENTHS_C,
    TEMP_MIN_TENTHS_C,
    archives_summary,
    digitisation_position,
    lend_item,
    return_item,
    scan_cost_cents,
    storage_breach,
)

__all__ = (
    "COMMANDS",
    "FORMATS",
    "HUMIDITY_MAX_PCT",
    "HUMIDITY_MIN_PCT",
    "ITEM_SPEC",
    "LOAN_SPEC",
    "MAX_LOAN_DAYS",
    "READING_SPEC",
    "SCAN_CENTS_PER_PAGE",
    "SCAN_SPEC",
    "SPECS",
    "TEMP_MAX_TENTHS_C",
    "TEMP_MIN_TENTHS_C",
    "add_item",
    "archives_summary",
    "catalogue",
    "digitisation_position",
    "lend",
    "lend_item",
    "list_items",
    "list_loans",
    "list_readings",
    "list_scans",
    "position",
    "record_reading",
    "return_cmd",
    "return_item",
    "scan",
    "scan_cost_cents",
    "storage_breach",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    formats=FORMATS,
    scan_cents_per_page=SCAN_CENTS_PER_PAGE,
    temp_band_tenths_c=[TEMP_MIN_TENTHS_C, TEMP_MAX_TENTHS_C],
    humidity_band_pct=[HUMIDITY_MIN_PCT, HUMIDITY_MAX_PCT],
    max_loan_days=MAX_LOAN_DAYS,
)
list_items = commands.lister(
    "archive_items", order="year", filters=("item_format", "status", "storage_box")
)
add_item = commands.creator(
    "archive_items",
    (
        "title",
        "item_format",
        "year",
        "pages",
        "provenance",
        "donor_name",
        "storage_box",
        "insurance_value_cents",
    ),
)
scan = commands.creator(
    "archive_scans",
    ("item_id", "scanned_at", "pages_scanned", "cost_cents", "operator_name"),
)
list_scans = commands.lister("archive_scans", order="scanned_at", int_filters=("item_id",))
record_reading = commands.creator(
    "archive_storage_readings",
    ("read_at", "store_room", "temp_tenths_c", "humidity_pct"),
)
list_readings = commands.lister(
    "archive_storage_readings", order="read_at", filters=("store_room", "breach")
)
list_loans = commands.lister(
    "archive_loans", order="taken_at", filters=("status",), int_filters=("item_id",)
)


position = commands.delegate(digitisation_position, "item_id:int")


lend = commands.delegate(
    lend_item,
    "item_id:int",
    "borrower",
    "exhibition",
    "taken_at",
    "return_due_at",
)


return_cmd = commands.delegate(return_item, "loan_id:int", "returned_at")


summary = commands.delegate(archives_summary, "window")


COMMANDS = commands.registry(
    "archives",
    ("catalogue", "Formats, scan prices, storage bands.", catalogue),
    ("items", "Archive item register (manager).", list_items),
    ("item-add", "Register an archive item (manager).", add_item),
    ("scan", "Record a digitisation batch (manager).", scan),
    ("scans", "Scan register (manager).", list_scans),
    ("position", "Digitisation position (manager).", position),
    ("reading", "Record a storage reading.", record_reading),
    ("readings", "Storage reading register (manager).", list_readings),
    ("lend", "Lend an item to an exhibition (manager).", lend),
    ("loans", "Loan register (manager).", list_loans),
    ("return", "Return a loaned item (manager).", return_cmd),
    ("summary", "Archive summary over a window (manager).", summary),
)
