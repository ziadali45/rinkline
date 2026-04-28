"""Service layer for archives: specs, pure rules, and domain logic.

Split from ``archives`` (archives: memorabilia, digitisation, and storage conditions) so the
declarative and transactional half reads separately from the CLI
wiring; ``archives`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, specs_of, stamp, status, text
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

SPECS = specs_of(ITEM_SPEC, SCAN_SPEC, READING_SPEC, LOAN_SPEC)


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
    # Aggregates run in SQL: items, scans, and readings used to
    # load whole tables/windows just to count and sum them here.
    # Breaches are the recorded readings whose breach is not the
    # clean marker, counted by exclusion in the same window.
    window = store.window(start, end)
    readings = window.count("archive_storage_readings", "read_at", status="recorded")
    clean = store.count_between(
        "archive_storage_readings",
        "read_at",
        start,
        end,
        where={"status": "recorded", "breach": "none"},
    )
    return {
        "items": store.count("archive_items"),
        "by_format": store.group_counts("archive_items", "item_format", choices=FORMATS),
        "on_loan": store.count("archive_items", {"status": "on_loan"}),
        "pages_scanned": window.total(
            "archive_scans", "pages_scanned", "scanned_at", status="recorded"
        ),
        "scan_cost_cents": window.total(
            "archive_scans", "cost_cents", "scanned_at", status="recorded"
        ),
        "storage_readings": readings,
        "storage_breaches": readings - clean,
    }
