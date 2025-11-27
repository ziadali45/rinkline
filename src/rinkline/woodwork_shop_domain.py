"""Domain layer for the woodwork shop: benches, timber, projects.

Split from ``woodwork_shop_services`` so the declarative half —
board-foot arithmetic, sharpening angles, finish coverage,
validators, and specs — reads separately from the transactional
services; ``woodwork_shop`` wires the CLI. Timber dimensions
are millimetres, moisture basis points, money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BENCH_TYPES = ("joinery", "carving", "turning")
SKILLS = ("beginner", "intermediate", "advanced")
SPECIES = ("oak", "ash", "pine", "walnut", "cherry", "beech")
TOOL_KINDS = ("plane", "chisel", "saw", "router")
FINISHES = ("oil", "wax", "varnish", "shellac")
BENCH_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
LOT_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "milling", "joinery", "finishing", "completed", "abandoned")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
TOOL_STATUSES = ("sharp", "dull", "quarantined", "retired")
# One board foot is 144 cubic inches: 2,359,737 cubic millimetres.
MM3_PER_BOARD_FOOT = 2_359_737
# Bench hire per hour in cents by skill; advanced members need
# no supervision, beginners price in a technician's eye.
HOURLY_CENTS = {"beginner": 900, "intermediate": 600, "advanced": 450}
# Honing angle ranges in degrees by tool kind.
ANGLE_RANGES = {"plane": (25, 30), "chisel": (20, 30), "saw": (12, 20), "router": (10, 18)}
# Finish coverage in millilitres per square metre per coat, and
# drying hours before the next coat may go on.
FINISH_ML_PER_M2 = {"oil": 80, "wax": 40, "varnish": 100, "shellac": 60}
FINISH_DRYING_HOURS = {"oil": 24, "wax": 2, "varnish": 12, "shellac": 4}
# Timber is ready to work between eight and twelve percent
# moisture; wetter stock moves after the joints are cut.
MOISTURE_MIN_BP = 800
MOISTURE_MAX_BP = 1_200
WASTE_BP = 1_500
LOW_BOARDS = 5
BENCH_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
LOT_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}


def board_feet_x100(length_mm: int, width_mm: int, thickness_mm: int) -> int:
    """Timber volume in hundredths of a board foot, exact."""
    if min(length_mm, width_mm, thickness_mm) < 1:
        raise ValidationError("timber dimensions must be positive")
    return length_mm * width_mm * thickness_mm * 100 // MM3_PER_BOARD_FOOT


def boards_needed(project_mm3: int, board_mm3: int) -> int:
    """Boards to set aside for a project volume, waste included."""
    if project_mm3 < 1 or board_mm3 < 1:
        raise ValidationError("volumes must be positive")
    with_waste = project_mm3 * (10_000 + WASTE_BP) // 10_000
    return (with_waste + board_mm3 - 1) // board_mm3


def moisture_ready(moisture_bp: int) -> bool:
    """Whether timber moisture sits in the workable band."""
    return MOISTURE_MIN_BP <= moisture_bp <= MOISTURE_MAX_BP


def angle_ok(kind: str, angle_degrees: int) -> bool:
    """Whether a honing angle sits in the tool kind's range."""
    if kind not in ANGLE_RANGES:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    low, high = ANGLE_RANGES[kind]
    return low <= angle_degrees <= high


def finish_ml(finish: str, area_mm2: int, coats: int) -> int:
    """Finish volume for an area and coat count, rounded up."""
    if finish not in FINISH_ML_PER_M2:
        raise ValidationError(f"finish must be one of {', '.join(FINISHES)}: {finish!r}")
    if area_mm2 < 1 or coats < 1:
        raise ValidationError("area and coats must be positive")
    return (area_mm2 * FINISH_ML_PER_M2[finish] * coats + 999_999) // 1_000_000


def booking_fee_cents(minutes: int, skill: str) -> int:
    """Bench hire for a booking length at the skill hourly rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(SKILLS)}: {skill!r}")
    return HOURLY_CENTS[skill] * minutes // 60


def booking_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a bench booking runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "bench booking")
    return int((ends - starts).total_seconds()) // 60


def _check_booking(store: Store, values: Record) -> None:
    bench = store.get("woodwork_benches", int(values["bench_id"]))
    member = store.get("woodwork_members", int(values["member_id"]))
    minutes = booking_minutes(str(values["starts_at"]), str(values["ends_at"]))
    require_computed(values, "fee_cents", booking_fee_cents(minutes, str(member["skill"])))
    if not creating(values):
        return
    if bench["status"] in ("under_repair", "retired"):
        raise ConflictError(f"bench is {bench['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("bench_id", "bench"), ("member_id", "member")):
        clash = store.overlapping(
            "woodwork_bookings", starts, ends, where={field: int(values[field])}
        )
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_timber_use(store: Store, values: Record) -> None:
    project = store.get("woodwork_projects", int(values["project_id"]))
    lot = store.get("woodwork_timber_lots", int(values["timber_lot_id"]))
    if str(lot["species"]) != str(project["species"]):
        raise ValidationError("timber species does not match the project")
    require_computed(
        values, "cost_cents", int(values["boards"]) * int(lot["price_cents_per_board"])
    )
    if not creating(values):
        return
    if project["status"] in ("completed", "abandoned"):
        raise ConflictError(f"project is {project['status']}")
    if int(values["boards"]) > int(lot["boards_left"]):
        raise ConflictError(f"timber lot holds {lot['boards_left']} boards")


def _check_sharpening(store: Store, values: Record) -> None:
    tool = store.get("woodwork_tools", int(values["tool_id"]))
    require_computed(
        values, "passed", 1 if angle_ok(str(tool["kind"]), int(values["angle_degrees"])) else 0
    )


def _check_moisture(store: Store, values: Record) -> None:
    store.get("woodwork_projects", int(values["project_id"]))
    require_computed(values, "ready", 1 if moisture_ready(int(values["moisture_bp"])) else 0)


def _check_finish(store: Store, values: Record) -> None:
    project = store.get("woodwork_projects", int(values["project_id"]))
    area = int(project["length_mm"]) * int(project["width_mm"])
    require_computed(
        values, "ml_used", finish_ml(str(values["finish"]), area, int(values["coats"]))
    )
    if creating(values) and project["status"] not in ("finishing", "joinery"):
        raise ConflictError(f"project is {project['status']}; finish needs joinery done")


BENCH_SPEC = spec(
    "woodwork_benches",
    code=text(max_length=20),
    name=text(max_length=60),
    bench_type=text(choices=BENCH_TYPES),
    vice_count=count(minimum=0, maximum=8),
    status=status("available", BENCH_STATUSES),
    unique=("code",),
    transitions=BENCH_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "woodwork_members",
    name=text(),
    skill=text(choices=SKILLS),
    email=email("email"),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions=MEMBER_TRANSITIONS,
)
TIMBER_SPEC = spec(
    "woodwork_timber_lots",
    code=text(max_length=20),
    species=text(choices=SPECIES),
    length_mm=count(minimum=100, maximum=6_000),
    width_mm=count(minimum=20, maximum=1_000),
    thickness_mm=count(minimum=5, maximum=200),
    boards_total=count(minimum=1, maximum=100_000),
    boards_left=count(minimum=0, maximum=100_000),
    price_cents_per_board=money(),
    status=status("available", LOT_STATUSES),
    unique=("code",),
    transitions=LOT_TRANSITIONS,
)
PROJECT_SPEC = spec(
    "woodwork_projects",
    member_id=ref(),
    title=text(max_length=80),
    species=text(choices=SPECIES),
    length_mm=count(minimum=50, maximum=5_000),
    width_mm=count(minimum=20, maximum=2_000),
    thickness_mm=count(minimum=5, maximum=200),
    status=status("planned", PROJECT_STATUSES),
    transitions={
        "planned": ("milling", "abandoned"),
        "milling": ("joinery", "abandoned"),
        "joinery": ("finishing",),
        "finishing": ("completed",),
    },
)
BOOKING_SPEC = spec(
    "woodwork_bookings",
    bench_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("booked", BOOKING_STATUSES),
    transitions=BOOKING_TRANSITIONS,
    validate=_check_booking,
)
TIMBER_USE_SPEC = recorded_spec(
    "woodwork_timber_uses",
    project_id=ref(),
    timber_lot_id=ref(),
    boards=count(minimum=1, maximum=10_000),
    used_at=stamp(),
    cost_cents=money(),
    validate=_check_timber_use,
)
TOOL_SPEC = spec(
    "woodwork_tools",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=TOOL_KINDS),
    status=status("sharp", TOOL_STATUSES),
    unique=("code",),
    transitions={
        "sharp": ("dull", "quarantined", "retired"),
        "dull": ("sharp", "quarantined"),
        "quarantined": ("sharp", "retired"),
    },
)
SHARPENING_SPEC = recorded_spec(
    "woodwork_sharpenings",
    tool_id=ref(),
    sharpened_at=stamp(),
    sharpener_name=text(),
    angle_degrees=count(minimum=5, maximum=60),
    passed=count(minimum=0, maximum=1),
    validate=_check_sharpening,
)
MOISTURE_SPEC = recorded_spec(
    "woodwork_moisture",
    project_id=ref(),
    measured_at=stamp(),
    moisture_bp=count(minimum=0, maximum=5_000),
    ready=count(minimum=0, maximum=1),
    validate=_check_moisture,
)
FINISH_SPEC = recorded_spec(
    "woodwork_finishes",
    project_id=ref(),
    finish=text(choices=FINISHES),
    coats=count(minimum=1, maximum=20),
    applied_at=stamp(),
    ml_used=count(minimum=0, maximum=100_000),
    validate=_check_finish,
)

SPECS = specs_of(
    BENCH_SPEC,
    MEMBER_SPEC,
    TIMBER_SPEC,
    PROJECT_SPEC,
    BOOKING_SPEC,
    TIMBER_USE_SPEC,
    TOOL_SPEC,
    SHARPENING_SPEC,
    MOISTURE_SPEC,
    FINISH_SPEC,
)
