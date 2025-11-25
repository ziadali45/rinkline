"""Domain layer for the printmaking studio: plates and editions.

Split from ``printmaking_studio_services`` so the declarative
half — edition pricing, ink and paper arithmetic, plate wear,
validators, and specs — reads separately from the transactional
services; ``printmaking_studio`` wires the CLI. Ink is whole
grams, dimensions millimetres, money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points

PRESS_KINDS = ("etching", "litho", "relief", "screen")
TECHNIQUES = ("etching", "aquatint", "drypoint", "linocut", "woodcut", "screenprint")
TIERS = ("member", "student", "resident")
QUALITIES = ("proof", "good", "spoiled")
PRESS_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PLATE_STATUSES = ("working", "editioning", "exhausted", "retired")
EDITION_STATUSES = ("open", "closed", "sold_out")
LOT_STATUSES = ("available", "low", "depleted", "retired")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
# Impressions a plate survives by technique before the image
# softens past selling: drypoint burr wears fastest of all.
PLATE_LIFE = {
    "etching": 200,
    "aquatint": 120,
    "drypoint": 30,
    "linocut": 500,
    "woodcut": 400,
    "screenprint": 1_000,
}
# Press hire per hour in cents by tier.
HOURLY_CENTS = {"member": 700, "student": 350, "resident": 250}
# A print needs a handling margin of paper beyond the plate.
PAPER_MARGIN_MM = 50
LOW_PAPER_SHEETS = 10
LOW_INK_GRAMS = 100
PRESSURE_PASS_BP = 7_500
# Ink film at full coverage, grams per square metre of plate.
INK_GRAMS_PER_M2 = 12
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


def plate_life(technique: str) -> int:
    """Impressions a plate of this technique survives."""
    if technique not in PLATE_LIFE:
        raise ValidationError(f"technique must be one of {', '.join(TECHNIQUES)}: {technique!r}")
    return PLATE_LIFE[technique]


def impression_price_cents(base_cents: int, number: int, edition_size: int) -> int:
    """Price of impression ``number`` as the edition thins out.

    The first half sells at base; each later tenth of the
    edition adds five percent of base, so the last impressions
    carry the scarcity the early buyers took a chance on.
    """
    if base_cents < 1 or edition_size < 1 or not 1 <= number <= edition_size:
        raise ValidationError("base, size, and number must sit inside the edition")
    share_bp = basis_points(number, edition_size, "edition size")
    steps = max(0, (share_bp - 5_000) // 1_000)
    return base_cents + base_cents * steps * 5 // 100


def ink_grams(width_mm: int, height_mm: int, coverage_bp: int) -> int:
    """Ink one impression lays down, whole grams, rounded up."""
    if width_mm < 1 or height_mm < 1 or not 0 <= coverage_bp <= 10_000:
        raise ValidationError("plate dimensions positive, coverage 0-10000 bp")
    area_m2_x10000 = width_mm * height_mm // 100
    grams_x10000 = area_m2_x10000 * INK_GRAMS_PER_M2 * coverage_bp // 10_000
    return max(1, (grams_x10000 + 9_999) // 10_000) if coverage_bp else 0


def paper_sheets_needed(impressions: int) -> int:
    """Sheets to set aside, a tenth extra for spoilage, rounded up."""
    if impressions < 1:
        raise ValidationError("impressions must be positive")
    return (impressions * 11 + 9) // 10


def sheet_fits_plate(
    sheet_width_mm: int, sheet_height_mm: int, plate_width_mm: int, plate_height_mm: int
) -> bool:
    """Whether a sheet leaves the handling margin round a plate."""
    margin = 2 * PAPER_MARGIN_MM
    return sheet_width_mm >= plate_width_mm + margin and sheet_height_mm >= plate_height_mm + margin


def booking_fee_cents(minutes: int, tier: str) -> int:
    """Press hire for a booking length at the tier hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if tier not in HOURLY_CENTS:
        raise ValidationError(f"tier must be one of {', '.join(TIERS)}: {tier!r}")
    return HOURLY_CENTS[tier] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a press booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "press booking")
    return int((ends - starts).total_seconds()) // 60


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
