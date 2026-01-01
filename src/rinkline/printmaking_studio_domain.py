"""Domain layer for the printmaking studio: plates and editions.

Split from ``printmaking_studio_services`` so the declarative
half — edition pricing, ink and paper arithmetic, plate wear,
validators, and specs — reads separately from the transactional
services; ``printmaking_studio`` wires the CLI. Ink is whole
grams, dimensions millimetres, money integer cents.
Reports live in ``printmaking_studio_reports``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.printmaking_studio_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.printmaking_studio_scoring import INK_GRAMS_PER_M2 as INK_GRAMS_PER_M2
from rinkline.printmaking_studio_scoring import PAPER_MARGIN_MM as PAPER_MARGIN_MM
from rinkline.printmaking_studio_scoring import PLATE_LIFE as PLATE_LIFE
from rinkline.printmaking_studio_scoring import TECHNIQUES as TECHNIQUES
from rinkline.printmaking_studio_scoring import TIERS as TIERS
from rinkline.printmaking_studio_scoring import booking_fee_cents as booking_fee_cents
from rinkline.printmaking_studio_scoring import booking_minutes as booking_minutes
from rinkline.printmaking_studio_scoring import impression_price_cents as impression_price_cents
from rinkline.printmaking_studio_scoring import ink_grams as ink_grams
from rinkline.printmaking_studio_scoring import paper_sheets_needed as paper_sheets_needed
from rinkline.printmaking_studio_scoring import plate_life as plate_life
from rinkline.printmaking_studio_scoring import sheet_fits_plate as sheet_fits_plate
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

PRESS_KINDS = ("etching", "litho", "relief", "screen")
QUALITIES = ("proof", "good", "spoiled")
PRESS_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PLATE_STATUSES = ("working", "editioning", "exhausted", "retired")
EDITION_STATUSES = ("open", "closed", "sold_out")
LOT_STATUSES = ("available", "low", "depleted", "retired")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
LOW_PAPER_SHEETS = 10
LOW_INK_GRAMS = 100
PRESSURE_PASS_BP = 7_500
PRESS_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
LOT_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}


def _check_booking(store: Store, values: Record) -> None:
    press = store.get("print_presses", int(values["press_id"]))
    member = store.get("print_members", int(values["member_id"]))
    minutes = booking_minutes(str(values["starts_at"]), str(values["ends_at"]))
    require_computed(values, "fee_cents", booking_fee_cents(minutes, str(member["tier"])))
    if not creating(values):
        return
    if press["status"] in ("under_repair", "retired"):
        raise ConflictError(f"press is {press['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("press_id", "press"), ("member_id", "member")):
        clash = store.overlapping("print_bookings", starts, ends, where={field: int(values[field])})
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_edition(store: Store, values: Record) -> None:
    plate = store.get("print_plates", int(values["plate_id"]))
    total = int(values["edition_size"]) + int(values["artist_proofs"])
    if total > plate_life(str(plate["technique"])):
        raise ValidationError(
            f"edition of {total} exceeds the plate's {plate_life(str(plate['technique']))} life"
        )
    if creating(values) and plate["status"] in ("exhausted", "retired"):
        raise ConflictError(f"plate is {plate['status']}")


def _check_impression(store: Store, values: Record) -> None:
    edition = store.get("print_editions", int(values["edition_id"]))
    plate = store.get("print_plates", int(edition["plate_id"]))
    paper = store.get("print_paper_lots", int(values["paper_lot_id"]))
    ink = store.get("print_ink_lots", int(values["ink_lot_id"]))
    expected_ink = ink_grams(
        int(plate["width_mm"]), int(plate["height_mm"]), int(values["coverage_bp"])
    )
    require_computed(values, "ink_grams", expected_ink)
    if not creating(values):
        return
    if edition["status"] != "open":
        raise ConflictError(f"edition is {edition['status']}")
    printed = store.count("print_impressions", {"edition_id": edition["id"], "status": "recorded"})
    if int(values["impression_number"]) != printed + 1:
        raise ValidationError(f"next impression number is {printed + 1}")
    if values["quality"] == "good":
        good = store.count(
            "print_impressions",
            {"edition_id": edition["id"], "quality": "good", "status": "recorded"},
        )
        if good >= int(edition["edition_size"]):
            raise ConflictError("edition already has its full count of good impressions")
    if not sheet_fits_plate(
        int(paper["sheet_width_mm"]),
        int(paper["sheet_height_mm"]),
        int(plate["width_mm"]),
        int(plate["height_mm"]),
    ):
        raise ValidationError("paper sheet leaves no handling margin round the plate")
    if int(paper["sheets_left"]) < 1:
        raise ConflictError("paper lot is out of sheets")
    if int(ink["grams_left"]) < expected_ink:
        raise ConflictError(f"ink lot holds {ink['grams_left']} g, not {expected_ink} g")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("print_presses", int(values["press_id"]))
    require_computed(values, "passed", 1 if int(values["pressure_bp"]) >= PRESSURE_PASS_BP else 0)


PRESS_SPEC = spec(
    "print_presses",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=PRESS_KINDS),
    bed_width_mm=count(minimum=100, maximum=3_000),
    bed_length_mm=count(minimum=100, maximum=4_000),
    status=status("available", PRESS_STATUSES),
    unique=("code",),
    transitions=PRESS_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "print_members",
    name=text(),
    tier=text(choices=TIERS),
    joined_at=stamp(),
    email=email("email"),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions=MEMBER_TRANSITIONS,
)
PLATE_SPEC = spec(
    "print_plates",
    member_id=ref(),
    title=text(max_length=80),
    technique=text(choices=TECHNIQUES),
    width_mm=count(minimum=10, maximum=2_000),
    height_mm=count(minimum=10, maximum=2_000),
    status=status("working", PLATE_STATUSES),
    transitions={
        "working": ("editioning", "retired"),
        "editioning": ("exhausted", "working"),
        "exhausted": ("retired",),
    },
)
EDITION_SPEC = spec(
    "print_editions",
    plate_id=ref(),
    edition_size=count(minimum=1, maximum=1_000),
    artist_proofs=count(minimum=0, maximum=50),
    base_price_cents=money(),
    started_at=stamp(),
    status=status("open", EDITION_STATUSES),
    transitions={"open": ("closed", "sold_out")},
    validate=_check_edition,
)
PAPER_SPEC = spec(
    "print_paper_lots",
    code=text(max_length=20),
    paper_name=text(max_length=60),
    sheets_total=count(minimum=1, maximum=100_000),
    sheets_left=count(minimum=0, maximum=100_000),
    sheet_width_mm=count(minimum=50, maximum=3_000),
    sheet_height_mm=count(minimum=50, maximum=3_000),
    price_cents_per_sheet=money(),
    status=status("available", LOT_STATUSES),
    unique=("code",),
    transitions=LOT_TRANSITIONS,
)
INK_SPEC = spec(
    "print_ink_lots",
    code=text(max_length=20),
    colour=text(max_length=40),
    grams_total=count(minimum=1, maximum=1_000_000),
    grams_left=count(minimum=0, maximum=1_000_000),
    price_cents_per_100g=money(),
    status=status("available", LOT_STATUSES),
    unique=("code",),
    transitions=LOT_TRANSITIONS,
)
IMPRESSION_SPEC = recorded_spec(
    "print_impressions",
    edition_id=ref(),
    paper_lot_id=ref(),
    ink_lot_id=ref(),
    impression_number=count(minimum=1, maximum=2_000),
    printed_at=stamp(),
    printer_name=text(),
    quality=text(choices=QUALITIES),
    coverage_bp=count(minimum=0, maximum=10_000),
    ink_grams=count(minimum=0, maximum=10_000),
    validate=_check_impression,
)
BOOKING_SPEC = spec(
    "print_bookings",
    press_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("booked", BOOKING_STATUSES),
    transitions=BOOKING_TRANSITIONS,
    validate=_check_booking,
)
INSPECTION_SPEC = recorded_spec(
    "print_inspections",
    press_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    pressure_bp=count(minimum=0, maximum=10_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)

SPECS = specs_of(
    PRESS_SPEC,
    MEMBER_SPEC,
    PLATE_SPEC,
    EDITION_SPEC,
    PAPER_SPEC,
    INK_SPEC,
    IMPRESSION_SPEC,
    BOOKING_SPEC,
    INSPECTION_SPEC,
)
