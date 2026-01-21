"""Domain layer for the woodwork shop: benches, timber, projects.

Split from ``woodwork_shop_services`` so the declarative half —
board-foot arithmetic, sharpening angles, finish coverage,
validators, and specs — reads separately from the transactional
services; ``woodwork_shop`` wires the CLI. Timber dimensions
are millimetres, moisture basis points, money integer cents.
Scoring constants and arithmetic live in ``woodwork_shop_scoring``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.woodwork_shop_scoring import ANGLE_RANGES as ANGLE_RANGES
from rinkline.woodwork_shop_scoring import BENCH_STATUSES as BENCH_STATUSES
from rinkline.woodwork_shop_scoring import BENCH_TRANSITIONS as BENCH_TRANSITIONS
from rinkline.woodwork_shop_scoring import BENCH_TYPES as BENCH_TYPES
from rinkline.woodwork_shop_scoring import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.woodwork_shop_scoring import BOOKING_TRANSITIONS as BOOKING_TRANSITIONS
from rinkline.woodwork_shop_scoring import FINISH_DRYING_HOURS as FINISH_DRYING_HOURS
from rinkline.woodwork_shop_scoring import FINISH_ML_PER_M2 as FINISH_ML_PER_M2
from rinkline.woodwork_shop_scoring import FINISHES as FINISHES
from rinkline.woodwork_shop_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.woodwork_shop_scoring import LOT_STATUSES as LOT_STATUSES
from rinkline.woodwork_shop_scoring import LOT_TRANSITIONS as LOT_TRANSITIONS
from rinkline.woodwork_shop_scoring import LOW_BOARDS as LOW_BOARDS
from rinkline.woodwork_shop_scoring import MEMBER_STATUSES as MEMBER_STATUSES
from rinkline.woodwork_shop_scoring import MEMBER_TRANSITIONS as MEMBER_TRANSITIONS
from rinkline.woodwork_shop_scoring import MM3_PER_BOARD_FOOT as MM3_PER_BOARD_FOOT
from rinkline.woodwork_shop_scoring import MOISTURE_MAX_BP as MOISTURE_MAX_BP
from rinkline.woodwork_shop_scoring import MOISTURE_MIN_BP as MOISTURE_MIN_BP
from rinkline.woodwork_shop_scoring import PROJECT_STATUSES as PROJECT_STATUSES
from rinkline.woodwork_shop_scoring import SKILLS as SKILLS
from rinkline.woodwork_shop_scoring import SPECIES as SPECIES
from rinkline.woodwork_shop_scoring import TOOL_KINDS as TOOL_KINDS
from rinkline.woodwork_shop_scoring import TOOL_STATUSES as TOOL_STATUSES
from rinkline.woodwork_shop_scoring import WASTE_BP as WASTE_BP
from rinkline.woodwork_shop_scoring import angle_ok as angle_ok
from rinkline.woodwork_shop_scoring import board_feet_x100 as board_feet_x100
from rinkline.woodwork_shop_scoring import boards_needed as boards_needed
from rinkline.woodwork_shop_scoring import booking_fee_cents as booking_fee_cents
from rinkline.woodwork_shop_scoring import booking_minutes as booking_minutes
from rinkline.woodwork_shop_scoring import finish_ml as finish_ml
from rinkline.woodwork_shop_scoring import moisture_ready as moisture_ready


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
