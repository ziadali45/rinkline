"""Domain layer for the glassblowing studio: furnaces and pieces.

Split from ``glassblowing_studio_services`` so the declarative
half — annealing schedules, gather costs, booking fees,
validators, and specs — reads separately from the transactional
services; ``glassblowing_studio`` wires the CLI. Weights are
grams, temperatures whole degrees Celsius, money integer cents,
and shares basis points.
Reports live in ``glassblowing_studio_reports``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.glassblowing_studio_scoring import ANNEAL_PEAK_C as ANNEAL_PEAK_C
from rinkline.glassblowing_studio_scoring import FURNACE_KINDS as FURNACE_KINDS
from rinkline.glassblowing_studio_scoring import GAS_CENTS_PER_KG as GAS_CENTS_PER_KG
from rinkline.glassblowing_studio_scoring import GLASS_SKILLS as GLASS_SKILLS
from rinkline.glassblowing_studio_scoring import HOURLY_CENTS as HOURLY_CENTS
from rinkline.glassblowing_studio_scoring import MAX_COOLING_C_PER_HOUR as MAX_COOLING_C_PER_HOUR
from rinkline.glassblowing_studio_scoring import MIN_WALL_MM_X10 as MIN_WALL_MM_X10
from rinkline.glassblowing_studio_scoring import PIECE_KINDS as PIECE_KINDS
from rinkline.glassblowing_studio_scoring import ROOM_C as ROOM_C
from rinkline.glassblowing_studio_scoring import SOAK_MINUTES_PER_MM as SOAK_MINUTES_PER_MM
from rinkline.glassblowing_studio_scoring import TOOL_KINDS as TOOL_KINDS
from rinkline.glassblowing_studio_scoring import anneal_passed as anneal_passed
from rinkline.glassblowing_studio_scoring import cooling_hours as cooling_hours
from rinkline.glassblowing_studio_scoring import cullet_share_bp as cullet_share_bp
from rinkline.glassblowing_studio_scoring import furnace_fee_cents as furnace_fee_cents
from rinkline.glassblowing_studio_scoring import furnace_minutes as furnace_minutes
from rinkline.glassblowing_studio_scoring import gather_cost_cents as gather_cost_cents
from rinkline.glassblowing_studio_scoring import soak_minutes as soak_minutes
from rinkline.glassblowing_studio_scoring import wall_sound as wall_sound
from rinkline.glassblowing_studio_scoring import weight_variance_bp as weight_variance_bp
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

COLOURS = ("clear", "amber", "cobalt", "emerald", "ruby", "smoke")
FURNACE_STATUSES = ("hot", "cold", "maintenance", "retired")
GLASS_MEMBER_STATUSES = ("active", "suspended", "left")
GLASS_BATCH_STATUSES = ("available", "low", "depleted", "retired")
PIECE_STATUSES = ("planned", "gathering", "shaping", "annealing", "finished", "cracked")
GLASS_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
GLASS_TOOL_STATUSES = ("ready", "damaged", "retired")
GLASS_LOW_GRAMS = 5_000
FURNACE_TRANSITIONS = {
    "hot": ("cold", "maintenance", "retired"),
    "cold": ("hot", "maintenance", "retired"),
    "maintenance": ("cold", "retired"),
}
GLASS_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
GLASS_BATCH_TRANSITIONS = {
    "available": ("low", "depleted", "retired"),
    "low": ("available", "depleted", "retired"),
    "depleted": ("available", "retired"),
}
GLASS_BOOKING_TRANSITIONS = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}
GLASS_TOOL_TRANSITIONS = {
    "ready": ("damaged", "retired"),
    "damaged": ("ready", "retired"),
}


def _check_booking(store: Store, values: Record) -> None:
    furnace = store.get("glass_furnaces", int(values["furnace_id"]))
    member = store.get("glass_members", int(values["member_id"]))
    minutes = furnace_minutes(str(values["starts_at"]), str(values["ends_at"]))
    fee = furnace_fee_cents(
        minutes, str(member["skill"]), str(furnace["kind"]), int(furnace["capacity_kg"])
    )
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if furnace["status"] in ("maintenance", "retired"):
        raise ConflictError(f"furnace is {furnace['status']}")
    starts = parse_ts(str(values["starts_at"]))
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("furnace_id", "furnace"), ("member_id", "member")):
        clash = store.overlapping("glass_bookings", starts, ends, where={field: int(values[field])})
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_gather(store: Store, values: Record) -> None:
    piece = store.get("glass_pieces", int(values["piece_id"]))
    batch = store.get("glass_batches", int(values["batch_id"]))
    if str(batch["colour"]) != str(piece["colour"]):
        raise ValidationError("batch colour does not match the piece")
    cost = gather_cost_cents(int(values["grams"]), int(batch["price_cents_per_kg"]))
    require_computed(values, "cost_cents", cost)
    if not creating(values):
        return
    if piece["status"] in ("finished", "cracked"):
        raise ConflictError(f"piece is {piece['status']}")
    if int(values["grams"]) > int(batch["grams_left"]):
        raise ConflictError(f"batch holds {batch['grams_left']} grams")


def _check_annealing(store: Store, values: Record) -> None:
    piece = store.get("glass_pieces", int(values["piece_id"]))
    passed = anneal_passed(
        str(piece["kind"]),
        int(piece["thickness_mm"]),
        int(values["soak_minutes"]),
        int(values["cooling_rate_c_per_hour"]),
    )
    require_computed(values, "passed", 1 if passed else 0)


def _check_inspection(store: Store, values: Record) -> None:
    tool = store.get("glass_tools", int(values["tool_id"]))
    require_computed(
        values, "passed", 1 if wall_sound(str(tool["kind"]), int(values["wall_mm_x10"])) else 0
    )


FURNACE_SPEC = spec(
    "glass_furnaces",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=FURNACE_KINDS),
    capacity_kg=count(minimum=10, maximum=2_000),
    status=status("cold", FURNACE_STATUSES),
    unique=("code",),
    transitions=FURNACE_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "glass_members",
    name=text(),
    email=email("email"),
    joined_at=stamp(),
    skill=text(choices=GLASS_SKILLS),
    status=status("active", GLASS_MEMBER_STATUSES),
    transitions=GLASS_MEMBER_TRANSITIONS,
    unique=("email",),
)
BATCH_SPEC = spec(
    "glass_batches",
    code=text(max_length=20),
    colour=text(choices=COLOURS),
    grams_total=count(minimum=1_000, maximum=5_000_000),
    grams_left=count(minimum=0, maximum=5_000_000),
    cullet_grams=count(minimum=0, maximum=5_000_000),
    price_cents_per_kg=money(),
    status=status("available", GLASS_BATCH_STATUSES),
    unique=("code",),
    transitions=GLASS_BATCH_TRANSITIONS,
)
PIECE_SPEC = spec(
    "glass_pieces",
    member_id=ref(),
    title=text(max_length=80),
    kind=text(choices=PIECE_KINDS),
    colour=text(choices=COLOURS),
    target_grams=count(minimum=10, maximum=50_000),
    thickness_mm=count(minimum=1, maximum=80),
    status=status("planned", PIECE_STATUSES),
    transitions={
        "planned": ("gathering", "cracked"),
        "gathering": ("shaping", "cracked"),
        "shaping": ("annealing", "cracked"),
        "annealing": ("finished", "cracked"),
    },
)
BOOKING_SPEC = spec(
    "glass_bookings",
    furnace_id=ref(),
    member_id=ref(),
    fee_cents=money(),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("booked", GLASS_BOOKING_STATUSES),
    validate=_check_booking,
    transitions=GLASS_BOOKING_TRANSITIONS,
)
GATHER_SPEC = recorded_spec(
    "glass_gathers",
    piece_id=ref(),
    batch_id=ref(),
    grams=count(minimum=10, maximum=50_000),
    gathered_at=stamp(),
    cost_cents=money(),
    validate=_check_gather,
)
ANNEALING_SPEC = recorded_spec(
    "glass_annealings",
    piece_id=ref(),
    started_at=stamp(),
    annealer_name=text(),
    soak_minutes=count(minimum=0, maximum=10_000),
    cooling_rate_c_per_hour=count(minimum=1, maximum=500),
    passed=count(minimum=0, maximum=1),
    validate=_check_annealing,
)
TOOL_SPEC = spec(
    "glass_tools",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=TOOL_KINDS),
    status=status("ready", GLASS_TOOL_STATUSES),
    unique=("code",),
    transitions=GLASS_TOOL_TRANSITIONS,
)
INSPECTION_SPEC = recorded_spec(
    "glass_inspections",
    tool_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    wall_mm_x10=count(minimum=0, maximum=200),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)


def _check_frit_use(store: Store, values: Record) -> None:
    piece = store.get("glass_pieces", int(values["piece_id"]))
    lot = store.get("glass_frit_lots", int(values["frit_lot_id"]))
    if str(lot["colour"]) != str(piece["colour"]):
        raise ValidationError("frit colour does not match the piece")
    cost = gather_cost_cents(int(values["grams"]), int(lot["price_cents_per_kg"]))
    require_computed(values, "cost_cents", cost)
    if not creating(values):
        return
    if piece["status"] in ("finished", "cracked"):
        raise ConflictError(f"piece is {piece['status']}")
    if int(values["grams"]) > int(lot["grams_left"]):
        raise ConflictError(f"frit lot holds {lot['grams_left']} grams")


FRIT_SPEC = spec(
    "glass_frit_lots",
    code=text(max_length=20),
    colour=text(choices=COLOURS),
    grams_total=count(minimum=100, maximum=500_000),
    grams_left=count(minimum=0, maximum=500_000),
    price_cents_per_kg=money(),
    status=status("available", GLASS_BATCH_STATUSES),
    unique=("code",),
    transitions=GLASS_BATCH_TRANSITIONS,
)

FRIT_USE_SPEC = recorded_spec(
    "glass_frit_uses",
    piece_id=ref(),
    frit_lot_id=ref(),
    grams=count(minimum=1, maximum=50_000),
    used_at=stamp(),
    cost_cents=money(),
    validate=_check_frit_use,
)

SPECS = specs_of(
    FURNACE_SPEC,
    MEMBER_SPEC,
    BATCH_SPEC,
    PIECE_SPEC,
    BOOKING_SPEC,
    GATHER_SPEC,
    ANNEALING_SPEC,
    TOOL_SPEC,
    INSPECTION_SPEC,
    FRIT_SPEC,
    FRIT_USE_SPEC,
)
