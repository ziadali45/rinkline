"""Domain layer for the photography club: cameras, outings, judging.

Split from ``photography_club_services`` so the declarative half
reads separately from the transactional service functions;
``photography_club`` wires the CLI. Focal lengths are whole
millimetres, crop factors tenths, apertures tenths of an f-stop
number, scores basis points, print sizes millimetres, and money
integer cents.
Pure arithmetic lives in ``photography_club_scoring``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.photography_club_scoring import CROP_TENTHS as CROP_TENTHS
from rinkline.photography_club_scoring import JUDGE_WEIGHTS as JUDGE_WEIGHTS
from rinkline.photography_club_scoring import MEMBER_TIERS as MEMBER_TIERS
from rinkline.photography_club_scoring import PAPER_RATE_CENTS as PAPER_RATE_CENTS
from rinkline.photography_club_scoring import PAPERS as PAPERS
from rinkline.photography_club_scoring import SENSORS as SENSORS
from rinkline.photography_club_scoring import TIER_FEE_BP as TIER_FEE_BP
from rinkline.photography_club_scoring import crop_tenths as crop_tenths
from rinkline.photography_club_scoring import effective_focal_mm as effective_focal_mm
from rinkline.photography_club_scoring import exposure_stops as exposure_stops
from rinkline.photography_club_scoring import hyperfocal_mm as hyperfocal_mm
from rinkline.photography_club_scoring import megapixels_needed as megapixels_needed
from rinkline.photography_club_scoring import outing_fee_cents as outing_fee_cents
from rinkline.photography_club_scoring import print_cost_cents as print_cost_cents
from rinkline.photography_club_scoring import weighted_score_bp as weighted_score_bp
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

MOUNTS = ("ef", "rf", "e_mount", "z_mount", "x_mount", "m43", "leica_m")
CATEGORIES = ("landscape", "portrait", "street", "wildlife", "macro", "architecture", "abstract")
CAMERA_STATUSES = ("available", "on_loan", "under_repair", "retired")
LENS_STATUSES = ("available", "on_loan", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
OUTING_STATUSES = ("scheduled", "open", "completed", "cancelled")
BOOKING_STATUSES = ("booked", "checked_in", "cancelled", "no_show")
ENTRY_STATUSES = ("submitted", "judged", "withdrawn", "disqualified")
PRINT_STATUSES = ("ordered", "printed", "collected", "cancelled")
MAX_ENTRIES_PER_MEMBER = 4


def _check_camera(_store: Store, values: Record) -> None:
    if int(values["crop_tenths"]) != CROP_TENTHS[str(values["sensor"])]:
        raise ValidationError("crop_tenths does not match the sensor")


def _check_lens(store: Store, values: Record) -> None:
    camera = store.get("photo_cameras", int(values["camera_id"]))
    if str(values["mount"]) != str(camera["mount"]):
        raise ConflictError(f"lens mount {values['mount']} does not fit camera {camera['code']}")


def _check_outing(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "photo outing")


def _check_booking(store: Store, values: Record) -> None:
    outing = store.get("photo_outings", int(values["outing_id"]))
    member = store.get("photo_members", int(values["member_id"]))
    expected = outing_fee_cents(int(outing["fee_cents"]), str(member["tier"]))
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    if outing["status"] not in ("scheduled", "open"):
        raise ConflictError(f"outing is {outing['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    booked = store.count(
        "photo_bookings", {"outing_id": outing["id"], "status": ("booked", "checked_in")}
    )
    if booked >= int(outing["capacity"]):
        raise ConflictError(f"outing is full at {outing['capacity']} places")
    same = store.count(
        "photo_bookings",
        {
            "outing_id": outing["id"],
            "member_id": member["id"],
            "status": ("booked", "checked_in"),
        },
    )
    if same:
        raise ConflictError("member already holds a place on this outing")


def _check_entry(store: Store, values: Record) -> None:
    member = store.get("photo_members", int(values["member_id"]))
    if creating(values) and member["status"] != "active":
        raise ConflictError(f"member is {member['status']}")
    if creating(values):
        live = store.count(
            "photo_entries", {"member_id": member["id"], "status": ("submitted", "judged")}
        )
        if live >= MAX_ENTRIES_PER_MEMBER:
            raise ConflictError(f"a member enters at most {MAX_ENTRIES_PER_MEMBER} prints")


def _check_score(store: Store, values: Record) -> None:
    entry = store.get("photo_entries", int(values["entry_id"]))
    if creating(values) and entry["status"] not in ("submitted", "judged"):
        raise ConflictError(f"entry is {entry['status']}")
    expected = weighted_score_bp(
        int(values["composition"]), int(values["technical"]), int(values["impact"])
    )
    require_computed(values, "score_bp", expected)


def _check_print(store: Store, values: Record) -> None:
    entry = store.get("photo_entries", int(values["entry_id"]))
    if creating(values) and entry["status"] in ("withdrawn", "disqualified"):
        raise ConflictError(f"entry is {entry['status']}")
    expected = print_cost_cents(
        int(values["width_mm"]), int(values["height_mm"]), str(values["paper"])
    )
    require_computed(values, "cost_cents", expected)


CAMERA_SPEC = spec(
    "photo_cameras",
    code=text(max_length=20),
    make=text(max_length=40),
    model=text(max_length=40),
    sensor=text(choices=SENSORS),
    mount=text(choices=MOUNTS),
    crop_tenths=count(minimum=1, maximum=40),
    megapixels=count(minimum=1, maximum=500),
    status=status("available", CAMERA_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "under_repair", "retired"),
        "on_loan": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
    validate=_check_camera,
)

LENS_SPEC = spec(
    "photo_lenses",
    code=text(max_length=20),
    camera_id=ref(),
    mount=text(choices=MOUNTS),
    focal_mm=count(minimum=4, maximum=2_000),
    aperture_tenths=count(minimum=10, maximum=320),
    weight_grams=count(minimum=1, maximum=20_000),
    status=status("available", LENS_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "under_repair", "retired"),
        "on_loan": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
    validate=_check_lens,
)

MEMBER_SPEC = spec(
    "photo_members",
    name=text(),
    email=email("email"),
    tier=text(choices=MEMBER_TIERS),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

OUTING_SPEC = spec(
    "photo_outings",
    title=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    location=text(max_length=80),
    capacity=count(minimum=1, maximum=500),
    fee_cents=money(),
    status=status("scheduled", OUTING_STATUSES),
    transitions={"scheduled": ("open", "cancelled"), "open": ("completed", "cancelled")},
    validate=_check_outing,
)

BOOKING_SPEC = spec(
    "photo_bookings",
    outing_id=ref(),
    member_id=ref(),
    fee_cents=money(),
    status=status("booked", BOOKING_STATUSES),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_booking,
)

ENTRY_SPEC = spec(
    "photo_entries",
    member_id=ref(),
    title=text(max_length=80),
    category=text(choices=CATEGORIES),
    submitted_at=stamp(),
    score_bp=count(minimum=0, maximum=10_000, default=0),
    status=status("submitted", ENTRY_STATUSES),
    transitions={
        "submitted": ("judged", "withdrawn", "disqualified"),
        "judged": ("disqualified",),
    },
    validate=_check_entry,
)

SCORE_SPEC = recorded_spec(
    "photo_scores",
    entry_id=ref(),
    judge_name=text(),
    judged_at=stamp(),
    composition=count(minimum=0, maximum=10),
    technical=count(minimum=0, maximum=10),
    impact=count(minimum=0, maximum=10),
    score_bp=count(minimum=0, maximum=10_000),
    validate=_check_score,
)

PRINT_SPEC = spec(
    "photo_prints",
    entry_id=ref(),
    ordered_at=stamp(),
    width_mm=count(minimum=10, maximum=2_000),
    height_mm=count(minimum=10, maximum=2_000),
    paper=text(choices=PAPERS),
    cost_cents=money(),
    status=status("ordered", PRINT_STATUSES),
    transitions={
        "ordered": ("printed", "cancelled"),
        "printed": ("collected",),
    },
    validate=_check_print,
)

SPECS = specs_of(
    CAMERA_SPEC,
    LENS_SPEC,
    MEMBER_SPEC,
    OUTING_SPEC,
    BOOKING_SPEC,
    ENTRY_SPEC,
    SCORE_SPEC,
    PRINT_SPEC,
)
