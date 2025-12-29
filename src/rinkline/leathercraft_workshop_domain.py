"""Domain layer for the leathercraft workshop: hides and stitching.

Split from ``leathercraft_workshop_services`` so the declarative
half — hide yield, stitch counts, dye volumes, validators, and
specs — reads separately from the transactional services;
``leathercraft_workshop`` wires the CLI. Areas are square
decimetres, thickness tenths of a millimetre, thread
millimetres, and money integer cents.
Reports live in ``leathercraft_workshop_reports``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.leathercraft_workshop_scoring import ANGLE_WINDOW as ANGLE_WINDOW
from rinkline.leathercraft_workshop_scoring import BENCH_KINDS as BENCH_KINDS
from rinkline.leathercraft_workshop_scoring import DYE_COLOURS as DYE_COLOURS
from rinkline.leathercraft_workshop_scoring import DYE_ML_PER_DM2 as DYE_ML_PER_DM2
from rinkline.leathercraft_workshop_scoring import HIDE_SPECIES as HIDE_SPECIES
from rinkline.leathercraft_workshop_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.leathercraft_workshop_scoring import ITEM_KINDS as ITEM_KINDS
from rinkline.leathercraft_workshop_scoring import LEATHER_BENCH_STATUSES as LEATHER_BENCH_STATUSES
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_BENCH_TRANSITIONS as LEATHER_BENCH_TRANSITIONS,
)
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_BOOKING_STATUSES as LEATHER_BOOKING_STATUSES,
)
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_BOOKING_TRANSITIONS as LEATHER_BOOKING_TRANSITIONS,
)
from rinkline.leathercraft_workshop_scoring import LEATHER_HIDE_STATUSES as LEATHER_HIDE_STATUSES
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_HIDE_TRANSITIONS as LEATHER_HIDE_TRANSITIONS,
)
from rinkline.leathercraft_workshop_scoring import LEATHER_LOW_DM2 as LEATHER_LOW_DM2
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_MEMBER_STATUSES as LEATHER_MEMBER_STATUSES,
)
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_MEMBER_TRANSITIONS as LEATHER_MEMBER_TRANSITIONS,
)
from rinkline.leathercraft_workshop_scoring import LEATHER_SKILLS as LEATHER_SKILLS
from rinkline.leathercraft_workshop_scoring import LEATHER_TOOL_STATUSES as LEATHER_TOOL_STATUSES
from rinkline.leathercraft_workshop_scoring import (
    LEATHER_TOOL_TRANSITIONS as LEATHER_TOOL_TRANSITIONS,
)
from rinkline.leathercraft_workshop_scoring import PROJECT_STATUSES as PROJECT_STATUSES
from rinkline.leathercraft_workshop_scoring import STITCH_WINDOW_X10 as STITCH_WINDOW_X10
from rinkline.leathercraft_workshop_scoring import THREAD_FACTOR_BP as THREAD_FACTOR_BP
from rinkline.leathercraft_workshop_scoring import TOOL_KINDS as TOOL_KINDS
from rinkline.leathercraft_workshop_scoring import WASTE_BP as WASTE_BP
from rinkline.leathercraft_workshop_scoring import angle_sound as angle_sound
from rinkline.leathercraft_workshop_scoring import bench_fee_cents as bench_fee_cents
from rinkline.leathercraft_workshop_scoring import bench_minutes as bench_minutes
from rinkline.leathercraft_workshop_scoring import dye_ml as dye_ml
from rinkline.leathercraft_workshop_scoring import hides_needed as hides_needed
from rinkline.leathercraft_workshop_scoring import stitch_count as stitch_count
from rinkline.leathercraft_workshop_scoring import stitch_passed as stitch_passed
from rinkline.leathercraft_workshop_scoring import thread_mm as thread_mm
from rinkline.leathercraft_workshop_scoring import usable_dm2 as usable_dm2
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of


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
