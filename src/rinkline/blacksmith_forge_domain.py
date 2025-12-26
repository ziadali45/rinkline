"""Domain layer for the blacksmith forge: hearths, steel, quenches.

Split from ``blacksmith_forge_services`` so the declarative half —
temper colours, quench hardness, steel costs, validators, and
specs — reads separately from the transactional services;
``blacksmith_forge`` wires the CLI. Weights are grams,
temperatures whole degrees Celsius, hardness tenths of a
Rockwell point, and money integer cents.
Reports live in ``blacksmith_forge_reports``.
"""

from __future__ import annotations

from rinkline.blacksmith_forge_scoring import CARBON_BP as CARBON_BP
from rinkline.blacksmith_forge_scoring import EXPECTED_HRC_X10 as EXPECTED_HRC_X10
from rinkline.blacksmith_forge_scoring import FORGE_SKILLS as FORGE_SKILLS
from rinkline.blacksmith_forge_scoring import FUEL_CENTS_PER_HOUR as FUEL_CENTS_PER_HOUR
from rinkline.blacksmith_forge_scoring import HEARTH_KINDS as HEARTH_KINDS
from rinkline.blacksmith_forge_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.blacksmith_forge_scoring import MAX_FLATNESS_UM as MAX_FLATNESS_UM
from rinkline.blacksmith_forge_scoring import QUENCH_MEDIA as QUENCH_MEDIA
from rinkline.blacksmith_forge_scoring import QUENCH_WINDOW_C as QUENCH_WINDOW_C
from rinkline.blacksmith_forge_scoring import SAFE_MEDIA as SAFE_MEDIA
from rinkline.blacksmith_forge_scoring import STEEL_GRADES as STEEL_GRADES
from rinkline.blacksmith_forge_scoring import TEMPER_BANDS as TEMPER_BANDS
from rinkline.blacksmith_forge_scoring import TOOL_KINDS as TOOL_KINDS
from rinkline.blacksmith_forge_scoring import carbon_bp as carbon_bp
from rinkline.blacksmith_forge_scoring import face_sound as face_sound
from rinkline.blacksmith_forge_scoring import grind_loss_bp as grind_loss_bp
from rinkline.blacksmith_forge_scoring import hearth_fee_cents as hearth_fee_cents
from rinkline.blacksmith_forge_scoring import hearth_minutes as hearth_minutes
from rinkline.blacksmith_forge_scoring import quench_passed as quench_passed
from rinkline.blacksmith_forge_scoring import steel_cost_cents as steel_cost_cents
from rinkline.blacksmith_forge_scoring import temper_colour as temper_colour
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

PROJECT_KINDS = ("knife", "hook", "hinge", "tool_head", "sculpture")
HEARTH_STATUSES = ("lit", "cold", "maintenance", "retired")
FORGE_MEMBER_STATUSES = ("active", "suspended", "left")
FORGE_LOT_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "forging", "grinding", "heat_treat", "finished", "scrapped")
FORGE_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
FORGE_TOOL_STATUSES = ("ready", "dressed", "damaged", "retired")
FORGE_LOW_BARS = 4
HEARTH_TRANSITIONS = {
    "lit": ("cold", "maintenance", "retired"),
    "cold": ("lit", "maintenance", "retired"),
    "maintenance": ("cold", "retired"),
}
FORGE_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
FORGE_LOT_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}
FORGE_BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
FORGE_TOOL_TRANSITIONS = {
    "ready": ("dressed", "damaged", "retired"),
    "dressed": ("ready", "damaged"),
    "damaged": ("ready", "dressed", "retired"),
}


def _check_booking(store: Store, values: Record) -> None:
    hearth = store.get("forge_hearths", int(values["hearth_id"]))
    member = store.get("forge_members", int(values["member_id"]))
    minutes = hearth_minutes(str(values["starts_at"]), str(values["ends_at"]))
    fee = hearth_fee_cents(minutes, str(member["skill"]), str(hearth["kind"]))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if hearth["status"] in ("maintenance", "retired"):
        raise ConflictError(f"hearth is {hearth['status']}")
    if member["status"] != "active":
        raise ConflictError(f"smith {member['name']} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("hearth_id", "hearth"), ("member_id", "member")):
        clash = store.overlapping("forge_bookings", starts, ends, where={field: int(values[field])})
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_steel_use(store: Store, values: Record) -> None:
    project = store.get("forge_projects", int(values["project_id"]))
    lot = store.get("forge_steel_lots", int(values["steel_lot_id"]))
    if str(lot["grade"]) != str(project["grade"]):
        raise ValidationError("steel grade does not match the project")
    cost = steel_cost_cents(int(values["bars"]), int(lot["price_cents_per_bar"]))
    require_computed(values, "cost_cents", cost)
    if not creating(values):
        return
    if project["status"] in ("finished", "scrapped"):
        raise ConflictError(f"project is {project['status']}")
    if int(values["bars"]) > int(lot["bars_left"]):
        raise ConflictError(f"steel lot holds {lot['bars_left']} bars")


def _check_quench(store: Store, values: Record) -> None:
    project = store.get("forge_projects", int(values["project_id"]))
    passed = quench_passed(
        str(project["grade"]),
        str(values["medium"]),
        int(values["temp_c"]),
        int(values["hardness_hrc_x10"]),
    )
    require_computed(values, "passed", 1 if passed else 0)


def _check_dressing(store: Store, values: Record) -> None:
    tool = store.get("forge_tools", int(values["tool_id"]))
    require_computed(
        values, "passed", 1 if face_sound(str(tool["kind"]), int(values["flatness_um"])) else 0
    )


HEARTH_SPEC = spec(
    "forge_hearths",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=HEARTH_KINDS),
    firepot_mm=count(minimum=100, maximum=1_000),
    status=status("cold", HEARTH_STATUSES),
    unique=("code",),
    transitions=HEARTH_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "forge_members",
    name=text(),
    joined_at=stamp(),
    skill=text(choices=FORGE_SKILLS),
    email=email("email"),
    status=status("active", FORGE_MEMBER_STATUSES),
    transitions=FORGE_MEMBER_TRANSITIONS,
    unique=("email",),
)
STEEL_SPEC = spec(
    "forge_steel_lots",
    code=text(max_length=20),
    grade=text(choices=STEEL_GRADES),
    bar_weight_grams=count(minimum=100, maximum=50_000),
    bars_total=count(minimum=1, maximum=100_000),
    bars_left=count(minimum=0, maximum=100_000),
    price_cents_per_bar=money(),
    status=status("available", FORGE_LOT_STATUSES),
    unique=("code",),
    transitions=FORGE_LOT_TRANSITIONS,
)
PROJECT_SPEC = spec(
    "forge_projects",
    member_id=ref(),
    title=text(max_length=80),
    kind=text(choices=PROJECT_KINDS),
    grade=text(choices=STEEL_GRADES),
    target_grams=count(minimum=10, maximum=50_000),
    status=status("planned", PROJECT_STATUSES),
    transitions={
        "planned": ("forging", "scrapped"),
        "forging": ("grinding", "scrapped"),
        "grinding": ("heat_treat", "scrapped"),
        "heat_treat": ("finished", "scrapped"),
    },
)
BOOKING_SPEC = spec(
    "forge_bookings",
    hearth_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    fee_cents=money(),
    ends_at=stamp(),
    status=status("booked", FORGE_BOOKING_STATUSES),
    transitions=FORGE_BOOKING_TRANSITIONS,
    validate=_check_booking,
)
STEEL_USE_SPEC = recorded_spec(
    "forge_steel_uses",
    project_id=ref(),
    steel_lot_id=ref(),
    bars=count(minimum=1, maximum=10_000),
    used_at=stamp(),
    cost_cents=money(),
    validate=_check_steel_use,
)
QUENCH_SPEC = recorded_spec(
    "forge_quenches",
    project_id=ref(),
    quenched_at=stamp(),
    smith_name=text(),
    medium=text(choices=QUENCH_MEDIA),
    temp_c=count(minimum=100, maximum=1_300),
    hardness_hrc_x10=count(minimum=100, maximum=800),
    passed=count(minimum=0, maximum=1),
    validate=_check_quench,
)
TOOL_SPEC = spec(
    "forge_tools",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=TOOL_KINDS),
    status=status("ready", FORGE_TOOL_STATUSES),
    unique=("code",),
    transitions=FORGE_TOOL_TRANSITIONS,
)
DRESSING_SPEC = recorded_spec(
    "forge_dressings",
    tool_id=ref(),
    dressed_at=stamp(),
    dresser_name=text(),
    flatness_um=count(minimum=0, maximum=2_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_dressing,
)


def _check_coal_burn(store: Store, values: Record) -> None:
    lot = store.get("forge_coal_lots", int(values["coal_lot_id"]))
    cost = int(values["kg"]) * int(lot["price_cents_per_kg"])
    require_computed(values, "cost_cents", cost)
    if creating(values) and int(values["kg"]) > int(lot["kg_left"]):
        raise ConflictError(f"coal lot holds {lot['kg_left']} kg")


COAL_SPEC = spec(
    "forge_coal_lots",
    code=text(max_length=20),
    kg_total=count(minimum=1, maximum=100_000),
    kg_left=count(minimum=0, maximum=100_000),
    price_cents_per_kg=money(),
    status=status("available", FORGE_LOT_STATUSES),
    unique=("code",),
    transitions=FORGE_LOT_TRANSITIONS,
)

COAL_BURN_SPEC = recorded_spec(
    "forge_coal_burns",
    coal_lot_id=ref(),
    kg=count(minimum=1, maximum=100_000),
    burned_at=stamp(),
    cost_cents=money(),
    validate=_check_coal_burn,
)

SPECS = specs_of(
    HEARTH_SPEC,
    MEMBER_SPEC,
    STEEL_SPEC,
    PROJECT_SPEC,
    BOOKING_SPEC,
    STEEL_USE_SPEC,
    QUENCH_SPEC,
    TOOL_SPEC,
    DRESSING_SPEC,
    COAL_SPEC,
    COAL_BURN_SPEC,
)
