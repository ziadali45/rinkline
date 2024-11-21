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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

FORMATS = ("photograph", "programme", "ledger", "poster", "film", "textile", "other")
SCAN_CENTS_PER_PAGE = {
    "photograph": 120,
    "programme": 60,
    "ledger": 80,
    "poster": 200,
    "film": 500,
    "textile": 300,
    "other": 100,
}
TEMP_MIN_TENTHS_C = 160
TEMP_MAX_TENTHS_C = 200
HUMIDITY_MIN_PCT = 35
HUMIDITY_MAX_PCT = 55
MAX_LOAN_DAYS = 180


def scan_cost_cents(item_format: str, pages: int) -> int:
    try:
        rate = SCAN_CENTS_PER_PAGE[item_format]
    except KeyError:
        raise ValidationError(f"unknown archive format {item_format!r}") from None
    if pages < 1:
        raise ValidationError("pages must be at least 1")
    return rate * pages


def storage_breach(temp_tenths_c: int, humidity_pct: int) -> str:
    """'none', or which band the reading broke, stated plainly."""
    breaches = []
    if temp_tenths_c < TEMP_MIN_TENTHS_C:
        breaches.append("cold")
    if temp_tenths_c > TEMP_MAX_TENTHS_C:
        breaches.append("warm")
    if humidity_pct < HUMIDITY_MIN_PCT:
        breaches.append("dry")
    if humidity_pct > HUMIDITY_MAX_PCT:
        breaches.append("damp")
    return "+".join(breaches) if breaches else "none"


def _item(store: Store, item_id: int) -> Record:
    return store.get("archive_items", item_id)


def _validate_item(_store: Store, values: Record) -> None:
    if not str(values["provenance"]).strip():
        raise ValidationError("an archive item needs a provenance line")
    if int(values["pages"]) < 1:
        raise ValidationError("pages must be at least 1")


def _validate_scan(store: Store, values: Record) -> None:
    item = _item(store, int(values["item_id"]))
    if int(values["pages_scanned"]) > int(item["pages"]):
        raise ValidationError(
            f"batch claims {values['pages_scanned']} pages; the item holds {item['pages']}"
        )
    expected = scan_cost_cents(str(item["item_format"]), int(values["pages_scanned"]))
    if int(values["cost_cents"]) != expected:
        raise ValidationError(f"cost_cents must be the format-computed {expected}")


def _validate_reading(_store: Store, values: Record) -> None:
    values["breach"] = storage_breach(int(values["temp_tenths_c"]), int(values["humidity_pct"]))


def _validate_loan(store: Store, values: Record) -> None:
    if not creating(values):
        return
    item = _item(store, int(values["item_id"]))
    if item["status"] != "stored":
        raise ConflictError(f"item #{item['id']} is {item['status']}, not stored")
    taken = parse_ts(str(values["taken_at"]), "taken_at")
    due = parse_ts(str(values["return_due_at"]), "return_due_at")
    if due <= taken or due - taken > timedelta(days=MAX_LOAN_DAYS):
        raise ValidationError(f"archive loans run 1-{MAX_LOAN_DAYS} days")
    values["insurance_value_cents"] = item["insurance_value_cents"]


ITEM_SPEC = spec(
    "archive_items",
    title=text(max_length=120),
    item_format=text(choices=FORMATS),
    year=count(minimum=1800, maximum=2100),
    pages=count(minimum=1, maximum=100_000),
    provenance=text(max_length=300),
    donor_name=text(required=False, default=""),
    storage_box=text(max_length=40),
    insurance_value_cents=money(default=0),
    status=status("stored", ("stored", "on_loan", "conservation", "deaccessioned")),
    transitions={
        "stored": ("on_loan", "conservation", "deaccessioned"),
        "on_loan": ("stored",),
        "conservation": ("stored",),
    },
    validate=_validate_item,
)

SCAN_SPEC = spec(
    "archive_scans",
    item_id=ref(),
    scanned_at=stamp(),
    pages_scanned=count(minimum=1, maximum=100_000),
    cost_cents=money(default=0),
    operator_name=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_scan,
)

READING_SPEC = spec(
    "archive_storage_readings",
    read_at=stamp(),
    store_room=text(max_length=60),
    temp_tenths_c=count(minimum=-100, maximum=500),
    humidity_pct=count(minimum=0, maximum=100),
    breach=text(max_length=40, required=False, default="none"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

LOAN_SPEC = spec(
    "archive_loans",
    item_id=ref(),
    borrower=text(),
    exhibition=text(max_length=120),
    taken_at=stamp(),
    return_due_at=stamp(),
    returned_at=stamp(required=False),
    insurance_value_cents=money(default=0),
    status=status("out", ("out", "returned")),
    transitions={"out": ("returned",)},
    validate=_validate_loan,
)

SPECS = {s.table: s for s in (ITEM_SPEC, SCAN_SPEC, READING_SPEC, LOAN_SPEC)}


# -- service layer ---------------------------------------------------
def digitisation_position(store: Store, item_id: int) -> Record:
    """Pages scanned against pages held for one item."""
    item = _item(store, item_id)
    scans = [
        row
        for row in store.list("archive_scans", where={"item_id": item_id})
        if row["status"] == "recorded"
    ]
    scanned = commands.total_cents(scans, "pages_scanned")
    return {
        "item_id": item_id,
        "title": item["title"],
        "pages": item["pages"],
        "pages_scanned": scanned,
        "complete": scanned >= int(item["pages"]),
        "scan_cost_cents": commands.total_cents(scans, "cost_cents"),
        "remaining_cost_cents": scan_cost_cents(
            str(item["item_format"]), max(1, int(item["pages"]) - scanned)
        )
        if scanned < int(item["pages"])
        else 0,
    }


def lend_item(
    store: Store,
    item_id: int,
    borrower: str,
    exhibition: str,
    taken_at: str,
    return_due_at: str,
) -> Record:
    """Lend an item; loan row and item state move together."""
    parse_ts(taken_at, "taken_at")
    parse_ts(return_due_at, "return_due_at")
    with store.transaction():
        row = store.create(
            "archive_loans",
            {
                "item_id": item_id,
                "borrower": borrower,
                "exhibition": exhibition,
                "taken_at": taken_at,
                "return_due_at": return_due_at,
            },
        )
        store.transition("archive_items", item_id, "on_loan")
    return row


def return_item(store: Store, loan_id: int, returned_at: str) -> Record:
    moment = parse_ts(returned_at, "returned_at")
    loan = store.get("archive_loans", loan_id)
    if moment < parse_ts(str(loan["taken_at"])):
        raise ValidationError("returned_at cannot precede taken_at")
    with store.transaction():
        updated = store.transition(
            "archive_loans", loan_id, "returned", {"returned_at": returned_at}
        )
        store.transition("archive_items", int(loan["item_id"]), "stored")
    updated["days_late"] = max(0, (moment - parse_ts(str(loan["return_due_at"]))).days)
    return updated


def archives_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Items, scans, breaches, and loans over a window (manager)."""
    scans = store.list_between(
        "archive_scans",
        "scanned_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    readings = store.list_between(
        "archive_storage_readings",
        "read_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    items = store.list("archive_items")
    return {
        "items": len(items),
        "by_format": commands.counts_by(items, "item_format", FORMATS),
        "on_loan": commands.count_where(items, "status", "on_loan"),
        "pages_scanned": commands.total_cents(scans, "pages_scanned"),
        "scan_cost_cents": commands.total_cents(scans, "cost_cents"),
        "storage_readings": len(readings),
        "storage_breaches": sum(1 for row in readings if row["breach"] != "none"),
    }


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


@commands.options("item_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Digitisation position of one item (manager)."""
    return digitisation_position(ctx.store, commands.require_int(args, "item_id"))


@commands.options("item_id", "borrower", "exhibition", "taken_at", "return_due_at")
def lend(ctx: commands.Context, args: commands.Args) -> Record:
    """Lend an item to an exhibition (manager)."""
    return lend_item(
        ctx.store,
        commands.require_int(args, "item_id"),
        commands.require(args, "borrower"),
        commands.require(args, "exhibition"),
        commands.require(args, "taken_at"),
        commands.require(args, "return_due_at"),
    )


@commands.options("loan_id", "returned_at")
def return_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Return a loaned archive item (manager)."""
    return return_item(
        ctx.store,
        commands.require_int(args, "loan_id"),
        commands.require(args, "returned_at"),
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Archive summary over a window (manager)."""
    start, end = commands.date_window(args)
    return archives_summary(ctx.store, start, end)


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
