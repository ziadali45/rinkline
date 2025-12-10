"""Domain layer for the leathercraft workshop: hides and stitching.

Split from ``leathercraft_workshop_services`` so the declarative
half — hide yield, stitch counts, dye volumes, validators, and
specs — reads separately from the transactional services;
``leathercraft_workshop`` wires the CLI. Areas are square
decimetres, thickness tenths of a millimetre, thread
millimetres, and money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BENCH_KINDS = ("cutting", "stitching", "tooling")
LEATHER_SKILLS = ("beginner", "intermediate", "advanced")
HIDE_SPECIES = ("cow", "goat", "pig", "sheep")
ITEM_KINDS = ("wallet", "belt", "bag", "gloves", "sheath")
TOOL_KINDS = ("awl", "knife", "beveler", "pricking_iron", "skiver")
DYE_COLOURS = ("tan", "chestnut", "black", "oxblood", "natural")
LEATHER_BENCH_STATUSES = ("available", "in_use", "under_repair", "retired")
LEATHER_MEMBER_STATUSES = ("active", "suspended", "left")
LEATHER_HIDE_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "cutting", "stitching", "edging", "finished", "scrapped")
LEATHER_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
LEATHER_TOOL_STATUSES = ("sharp", "dull", "damaged", "retired")
# Bench time per hour in cents by skill; a beginner prices in
# the saddler checking every cut line before the knife falls.
HOURLY_CENTS = {"beginner": 1_200, "intermediate": 900, "advanced": 750}
# Cutting waste in basis points by species: goat hides are
# small and scarred at the edges, cow sides cut clean.
WASTE_BP = {"cow": 800, "goat": 1_800, "pig": 1_200, "sheep": 1_500}
# Saddle-stitch density window in stitches per centimetre,
# tenths, by item; gloves need fine stitches, sheaths coarse.
STITCH_WINDOW_X10 = {
    "wallet": (50, 70),
    "belt": (40, 60),
    "bag": (35, 55),
    "gloves": (60, 85),
    "sheath": (30, 45),
}
# Thread length factor in basis points of seam length: two
# needles crossing in every hole eat roughly four seam lengths.
THREAD_FACTOR_BP = 42_000
# Dye coverage in millilitres per square decimetre per coat.
DYE_ML_PER_DM2 = {"tan": 6, "chestnut": 7, "black": 8, "oxblood": 7, "natural": 4}
# Edge bevel angle window in degrees by tool kind; a skiver
# ground steep digs, ground shallow it skates.
ANGLE_WINDOW = {
    "awl": (15, 25),
    "knife": (20, 30),
    "beveler": (30, 45),
    "pricking_iron": (10, 20),
    "skiver": (12, 22),
}
LEATHER_LOW_DM2 = 20
LEATHER_BENCH_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
LEATHER_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
LEATHER_HIDE_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}
LEATHER_BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
LEATHER_TOOL_TRANSITIONS = {
    "sharp": ("dull", "damaged", "retired"),
    "dull": ("sharp", "damaged"),
    "damaged": ("sharp", "retired"),
}


def usable_dm2(species: str, area_dm2: int) -> int:
    """Cuttable area of a hide after species waste, exact."""
    if species not in WASTE_BP:
        raise ValidationError(f"species must be one of {', '.join(HIDE_SPECIES)}: {species!r}")
    if area_dm2 < 1:
        raise ValidationError("area_dm2 must be positive")
    return area_dm2 * (10_000 - WASTE_BP[species]) // 10_000


def hides_needed(species: str, hide_dm2: int, project_dm2: int) -> int:
    """Whole hides to set aside for a project area."""
    if project_dm2 < 1:
        raise ValidationError("project_dm2 must be positive")
    usable = usable_dm2(species, hide_dm2)
    if usable < 1:
        raise ValidationError("hide yields no usable area")
    return (project_dm2 + usable - 1) // usable


def stitch_count(seam_cm: int, stitches_per_cm_x10: int) -> int:
    """Stitches along a seam at a stated density, rounded up."""
    if seam_cm < 1 or stitches_per_cm_x10 < 1:
        raise ValidationError("seam and stitch density must be positive")
    return (seam_cm * stitches_per_cm_x10 + 9) // 10


def thread_mm(seam_cm: int) -> int:
    """Saddle-stitch thread for a seam, both needles counted."""
    if seam_cm < 1:
        raise ValidationError("seam_cm must be positive")
    return seam_cm * 10 * THREAD_FACTOR_BP // 10_000


def stitch_passed(item: str, stitches_per_cm_x10: int) -> bool:
    """Whether stitch density sits in the item's window."""
    if item not in STITCH_WINDOW_X10:
        raise ValidationError(f"item must be one of {', '.join(ITEM_KINDS)}: {item!r}")
    low, high = STITCH_WINDOW_X10[item]
    return low <= stitches_per_cm_x10 <= high


def dye_ml(colour: str, area_dm2: int, coats: int) -> int:
    """Dye volume for an area and coat count, exact."""
    if colour not in DYE_ML_PER_DM2:
        raise ValidationError(f"colour must be one of {', '.join(DYE_COLOURS)}: {colour!r}")
    if area_dm2 < 1 or coats < 1:
        raise ValidationError("area and coats must be positive")
    return DYE_ML_PER_DM2[colour] * area_dm2 * coats


def bench_fee_cents(minutes: int, skill: str) -> int:
    """Bench hire for a booking length at the skill rate."""
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(LEATHER_SKILLS)}: {skill!r}")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    return HOURLY_CENTS[skill] * minutes // 60


def bench_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a bench booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "bench booking")
    return int((ends - starts).total_seconds()) // 60


def angle_sound(kind: str, angle_degrees: int) -> bool:
    """Whether a strop angle sits in the tool kind's window."""
    if kind not in ANGLE_WINDOW:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    low, high = ANGLE_WINDOW[kind]
    return low <= angle_degrees <= high


def _check_booking(store: Store, values: Record) -> None:
    bench = store.get("leather_benches", int(values["bench_id"]))
    member = store.get("leather_members", int(values["member_id"]))
    minutes = bench_minutes(str(values["starts_at"]), str(values["ends_at"]))
    require_computed(values, "fee_cents", bench_fee_cents(minutes, str(member["skill"])))
    if not creating(values):
        return
    if bench["status"] in ("under_repair", "retired"):
        raise ConflictError(f"bench is {bench['status']}")
    if member["status"] != "active":
        raise ConflictError(f"maker {member['name']} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("bench_id", "bench"), ("member_id", "member")):
        clash = store.overlapping(
            "leather_bookings", starts, ends, where={field: int(values[field])}
        )
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_cut(store: Store, values: Record) -> None:
    project = store.get("leather_projects", int(values["project_id"]))
    hide = store.get("leather_hides", int(values["hide_id"]))
    if str(hide["species"]) != str(project["species"]):
        raise ValidationError("hide species does not match the project")
    cost = int(values["area_dm2"]) * int(hide["price_cents_per_dm2"])
    require_computed(values, "cost_cents", cost)
    if not creating(values):
        return
    if project["status"] in ("finished", "scrapped"):
        raise ConflictError(f"project is {project['status']}")
    if int(values["area_dm2"]) > int(hide["area_dm2_left"]):
        raise ConflictError(f"hide holds {hide['area_dm2_left']} dm2")


def _check_stitching(store: Store, values: Record) -> None:
    project = store.get("leather_projects", int(values["project_id"]))
    passed = stitch_passed(str(project["item"]), int(values["stitches_per_cm_x10"]))
    require_computed(values, "passed", 1 if passed else 0)
    require_computed(
        values, "stitches", stitch_count(int(values["seam_cm"]), int(values["stitches_per_cm_x10"]))
    )


def _check_dyeing(store: Store, values: Record) -> None:
    project = store.get("leather_projects", int(values["project_id"]))
    ml = dye_ml(str(values["colour"]), int(project["area_dm2"]), int(values["coats"]))
    require_computed(values, "ml_used", ml)
    if creating(values) and project["status"] not in ("edging", "stitching"):
        raise ConflictError(f"project is {project['status']}; dye needs stitching done")


def _check_stropping(store: Store, values: Record) -> None:
    tool = store.get("leather_tools", int(values["tool_id"]))
    require_computed(
        values, "passed", 1 if angle_sound(str(tool["kind"]), int(values["angle_degrees"])) else 0
    )


BENCH_SPEC = spec(
    "leather_benches",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=BENCH_KINDS),
    status=status("available", LEATHER_BENCH_STATUSES),
    unique=("code",),
    transitions=LEATHER_BENCH_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "leather_members",
    name=text(),
    skill=text(choices=LEATHER_SKILLS),
    joined_at=stamp(),
    email=email("email"),
    status=status("active", LEATHER_MEMBER_STATUSES),
    transitions=LEATHER_MEMBER_TRANSITIONS,
    unique=("email",),
)
HIDE_SPEC = spec(
    "leather_hides",
    code=text(max_length=20),
    species=text(choices=HIDE_SPECIES),
    thickness_mm_x10=count(minimum=5, maximum=80),
    area_dm2_total=count(minimum=10, maximum=100_000),
    area_dm2_left=count(minimum=0, maximum=100_000),
    price_cents_per_dm2=money(),
    status=status("available", LEATHER_HIDE_STATUSES),
    unique=("code",),
    transitions=LEATHER_HIDE_TRANSITIONS,
)
PROJECT_SPEC = spec(
    "leather_projects",
    member_id=ref(),
    title=text(max_length=80),
    item=text(choices=ITEM_KINDS),
    species=text(choices=HIDE_SPECIES),
    area_dm2=count(minimum=1, maximum=10_000),
    seam_cm=count(minimum=1, maximum=5_000),
    status=status("planned", PROJECT_STATUSES),
    transitions={
        "planned": ("cutting", "scrapped"),
        "cutting": ("stitching", "scrapped"),
        "stitching": ("edging", "scrapped"),
        "edging": ("finished",),
    },
)
BOOKING_SPEC = spec(
    "leather_bookings",
    bench_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("booked", LEATHER_BOOKING_STATUSES),
    fee_cents=money(),
    validate=_check_booking,
    transitions=LEATHER_BOOKING_TRANSITIONS,
)
CUT_SPEC = recorded_spec(
    "leather_cuts",
    project_id=ref(),
    hide_id=ref(),
    area_dm2=count(minimum=1, maximum=10_000),
    cut_at=stamp(),
    cost_cents=money(),
    validate=_check_cut,
)
STITCHING_SPEC = recorded_spec(
    "leather_stitchings",
    project_id=ref(),
    stitched_at=stamp(),
    stitcher_name=text(),
    seam_cm=count(minimum=1, maximum=5_000),
    stitches_per_cm_x10=count(minimum=10, maximum=150),
    stitches=count(minimum=0, maximum=1_000_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_stitching,
)
DYEING_SPEC = recorded_spec(
    "leather_dyeings",
    project_id=ref(),
    colour=text(choices=DYE_COLOURS),
    coats=count(minimum=1, maximum=10),
    dyed_at=stamp(),
    ml_used=count(minimum=0, maximum=100_000),
    validate=_check_dyeing,
)
TOOL_SPEC = spec(
    "leather_tools",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=TOOL_KINDS),
    status=status("sharp", LEATHER_TOOL_STATUSES),
    unique=("code",),
    transitions=LEATHER_TOOL_TRANSITIONS,
)
STROPPING_SPEC = recorded_spec(
    "leather_stroppings",
    tool_id=ref(),
    stropped_at=stamp(),
    stropper_name=text(),
    angle_degrees=count(minimum=5, maximum=60),
    passed=count(minimum=0, maximum=1),
    validate=_check_stropping,
)


def _check_thread_use(store: Store, values: Record) -> None:
    project = store.get("leather_projects", int(values["project_id"]))
    lot = store.get("leather_thread_lots", int(values["thread_lot_id"]))
    cost = int(values["metres"]) * int(lot["price_cents_per_metre"])
    require_computed(values, "cost_cents", cost)
    if not creating(values):
        return
    if project["status"] in ("finished", "scrapped"):
        raise ConflictError(f"project is {project['status']}")
    if int(values["metres"]) > int(lot["metres_left"]):
        raise ConflictError(f"thread lot holds {lot['metres_left']} metres")


THREAD_SPEC = spec(
    "leather_thread_lots",
    code=text(max_length=20),
    colour=text(choices=DYE_COLOURS),
    metres_total=count(minimum=1, maximum=100_000),
    metres_left=count(minimum=0, maximum=100_000),
    price_cents_per_metre=money(),
    status=status("available", LEATHER_HIDE_STATUSES),
    unique=("code",),
    transitions=LEATHER_HIDE_TRANSITIONS,
)
THREAD_USE_SPEC = recorded_spec(
    "leather_thread_uses",
    project_id=ref(),
    thread_lot_id=ref(),
    metres=count(minimum=1, maximum=10_000),
    used_at=stamp(),
    cost_cents=money(),
    validate=_check_thread_use,
)

SPECS = specs_of(
    BENCH_SPEC,
    MEMBER_SPEC,
    HIDE_SPEC,
    PROJECT_SPEC,
    BOOKING_SPEC,
    CUT_SPEC,
    STITCHING_SPEC,
    DYEING_SPEC,
    TOOL_SPEC,
    STROPPING_SPEC,
    THREAD_SPEC,
    THREAD_USE_SPEC,
)
