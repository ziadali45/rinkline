"""Domain layer for the blacksmith forge: hearths, steel, quenches.

Split from ``blacksmith_forge_services`` so the declarative half —
temper colours, quench hardness, steel costs, validators, and
specs — reads separately from the transactional services;
``blacksmith_forge`` wires the CLI. Weights are grams,
temperatures whole degrees Celsius, hardness tenths of a
Rockwell point, and money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

HEARTH_KINDS = ("coal", "gas", "induction")
FORGE_SKILLS = ("beginner", "intermediate", "advanced")
STEEL_GRADES = ("mild", "spring", "tool", "stainless", "damascus")
PROJECT_KINDS = ("knife", "hook", "hinge", "tool_head", "sculpture")
TOOL_KINDS = ("hammer", "tongs", "anvil", "hardy", "swage")
QUENCH_MEDIA = ("oil", "water", "brine", "air")
HEARTH_STATUSES = ("lit", "cold", "maintenance", "retired")
FORGE_MEMBER_STATUSES = ("active", "suspended", "left")
FORGE_LOT_STATUSES = ("available", "low", "depleted", "retired")
PROJECT_STATUSES = ("planned", "forging", "grinding", "heat_treat", "finished", "scrapped")
FORGE_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
FORGE_TOOL_STATUSES = ("ready", "dressed", "damaged", "retired")
# Hearth time per hour in cents by skill; a beginner prices in
# the smith watching the colour of every heat.
HOURLY_CENTS = {"beginner": 2_100, "intermediate": 1_650, "advanced": 1_350}
# Fuel surcharge per booking hour by hearth kind in cents; coal
# is cheap to buy and dear in the tending it demands.
FUEL_CENTS_PER_HOUR = {"coal": 300, "gas": 450, "induction": 240}
# Carbon content in basis points by grade: mild steel barely
# hardens, tool steel hardens hard and cracks if hurried.
CARBON_BP = {"mild": 20, "spring": 60, "tool": 95, "stainless": 45, "damascus": 75}
# Quench temperature window in degrees by grade; below the
# window the steel stays soft, above it the grain coarsens.
QUENCH_WINDOW_C = {
    "mild": (850, 920),
    "spring": (820, 880),
    "tool": (790, 850),
    "stainless": (1_000, 1_060),
    "damascus": (800, 860),
}
# Expected hardness after a sound quench, tenths of HRC, and
# the medium each grade tolerates without cracking.
EXPECTED_HRC_X10 = {"mild": 250, "spring": 520, "tool": 620, "stainless": 560, "damascus": 580}
SAFE_MEDIA = {
    "mild": ("oil", "water", "brine", "air"),
    "spring": ("oil", "air"),
    "tool": ("oil", "air"),
    "stainless": ("air", "oil"),
    "damascus": ("oil",),
}
# Temper colour bands: the oxide film names the temperature a
# polished blade was drawn back to, straw through blue.
TEMPER_BANDS = (
    (220, "pale_straw"),
    (240, "straw"),
    (260, "brown"),
    (280, "purple"),
    (300, "blue"),
)
# Face flatness ceiling in micrometres by tool kind; a dished
# anvil face prints its dish into every workpiece.
MAX_FLATNESS_UM = {"hammer": 80, "tongs": 150, "anvil": 60, "hardy": 50, "swage": 70}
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


def temper_colour(temp_c: int) -> str:
    """Oxide colour a tempering temperature draws on steel."""
    if temp_c < 180:
        return "bright"
    colour = "grey"
    for ceiling, name in TEMPER_BANDS:
        if temp_c <= ceiling:
            return name
        colour = name
    return colour if temp_c <= 340 else "grey"


def quench_passed(grade: str, medium: str, temp_c: int, hardness_hrc_x10: int) -> bool:
    """Whether a quench sat in window, medium, and hardness."""
    if grade not in QUENCH_WINDOW_C:
        raise ValidationError(f"grade must be one of {', '.join(STEEL_GRADES)}: {grade!r}")
    if medium not in QUENCH_MEDIA:
        raise ValidationError(f"medium must be one of {', '.join(QUENCH_MEDIA)}: {medium!r}")
    low, high = QUENCH_WINDOW_C[grade]
    return (
        low <= temp_c <= high
        and medium in SAFE_MEDIA[grade]
        and hardness_hrc_x10 >= EXPECTED_HRC_X10[grade] - 30
    )


def steel_cost_cents(bars: int, price_cents_per_bar: int) -> int:
    """Cost of whole bars drawn from a steel lot."""
    if bars < 1 or price_cents_per_bar < 0:
        raise ValidationError("bars must be positive and price non-negative")
    return bars * price_cents_per_bar


def grind_loss_bp(forged_grams: int, finished_grams: int) -> int:
    """Share of forged weight ground away, in basis points."""
    if forged_grams < 1 or finished_grams < 0 or finished_grams > forged_grams:
        raise ValidationError("finished grams must sit inside the forged weight")
    return (forged_grams - finished_grams) * 10_000 // forged_grams


def hearth_fee_cents(minutes: int, skill: str, hearth_kind: str) -> int:
    """Hearth time plus fuel, both scaled by booking length."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(FORGE_SKILLS)}: {skill!r}")
    if hearth_kind not in FUEL_CENTS_PER_HOUR:
        raise ValidationError(f"hearth kind must be one of {', '.join(HEARTH_KINDS)}")
    return (HOURLY_CENTS[skill] + FUEL_CENTS_PER_HOUR[hearth_kind]) * minutes // 60


def hearth_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a hearth booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "hearth booking")
    return int((ends - starts).total_seconds()) // 60


def face_sound(kind: str, flatness_um: int) -> bool:
    """Whether a tool face is flat enough for its kind."""
    if kind not in MAX_FLATNESS_UM:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    return flatness_um <= MAX_FLATNESS_UM[kind]


def carbon_bp(grade: str) -> int:
    """Carbon content of a steel grade in basis points."""
    if grade not in CARBON_BP:
        raise ValidationError(f"grade must be one of {', '.join(STEEL_GRADES)}: {grade!r}")
    return CARBON_BP[grade]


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
