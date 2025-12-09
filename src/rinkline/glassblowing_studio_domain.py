"""Domain layer for the glassblowing studio: furnaces and pieces.

Split from ``glassblowing_studio_services`` so the declarative
half — annealing schedules, gather costs, booking fees,
validators, and specs — reads separately from the transactional
services; ``glassblowing_studio`` wires the CLI. Weights are
grams, temperatures whole degrees Celsius, money integer cents,
and shares basis points.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

FURNACE_KINDS = ("pot", "tank", "day_tank")
GLASS_SKILLS = ("beginner", "intermediate", "advanced")
COLOURS = ("clear", "amber", "cobalt", "emerald", "ruby", "smoke")
PIECE_KINDS = ("vessel", "paperweight", "bauble", "platter", "goblet")
TOOL_KINDS = ("blowpipe", "punty", "jacks", "shears", "tweezers")
FURNACE_STATUSES = ("hot", "cold", "maintenance", "retired")
GLASS_MEMBER_STATUSES = ("active", "suspended", "left")
GLASS_BATCH_STATUSES = ("available", "low", "depleted", "retired")
PIECE_STATUSES = ("planned", "gathering", "shaping", "annealing", "finished", "cracked")
GLASS_BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
GLASS_TOOL_STATUSES = ("ready", "damaged", "retired")
# Bench time at the glory hole per hour in cents by skill; a
# beginner prices in the gaffer watching every gather.
HOURLY_CENTS = {"beginner": 2_400, "intermediate": 1_800, "advanced": 1_500}
# Gas surcharge per kilogram of furnace capacity per booking,
# because a big tank burns whether the piece is small or not.
GAS_CENTS_PER_KG = {"pot": 4, "tank": 9, "day_tank": 6}
# Annealing soak minutes per millimetre of wall thickness: thick
# work holds stress longer and needs the longer soak to relax.
SOAK_MINUTES_PER_MM = 12
# Fastest safe cooling through the strain range, degrees per
# hour by piece kind; platters warp if cooled like baubles.
MAX_COOLING_C_PER_HOUR = {
    "vessel": 60,
    "paperweight": 45,
    "bauble": 90,
    "platter": 35,
    "goblet": 55,
}
ANNEAL_PEAK_C = 510
ROOM_C = 25
# Minimum sound wall in tenths of a millimetre by tool kind; a
# thin blowpipe wall overheats hands and folds under load.
MIN_WALL_MM_X10 = {"blowpipe": 18, "punty": 15, "jacks": 8, "shears": 10, "tweezers": 6}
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


def soak_minutes(thickness_mm: int) -> int:
    """Annealing soak for a wall thickness, exact minutes."""
    if thickness_mm < 1:
        raise ValidationError("thickness_mm must be positive")
    return thickness_mm * SOAK_MINUTES_PER_MM


def cooling_hours(kind: str, rate_c_per_hour: int) -> int:
    """Whole hours to cool from the annealing peak to room heat."""
    if kind not in MAX_COOLING_C_PER_HOUR:
        raise ValidationError(f"kind must be one of {', '.join(PIECE_KINDS)}: {kind!r}")
    if rate_c_per_hour < 1:
        raise ValidationError("rate_c_per_hour must be positive")
    span = ANNEAL_PEAK_C - ROOM_C
    return (span + rate_c_per_hour - 1) // rate_c_per_hour


def anneal_passed(kind: str, thickness_mm: int, soak: int, rate_c_per_hour: int) -> bool:
    """Whether an annealing run soaked long and cooled slowly."""
    if kind not in MAX_COOLING_C_PER_HOUR:
        raise ValidationError(f"kind must be one of {', '.join(PIECE_KINDS)}: {kind!r}")
    return soak >= soak_minutes(thickness_mm) and rate_c_per_hour <= MAX_COOLING_C_PER_HOUR[kind]


def gather_cost_cents(grams: int, price_cents_per_kg: int) -> int:
    """Cost of one gather of molten glass, rounded up to a cent."""
    if grams < 1 or price_cents_per_kg < 0:
        raise ValidationError("grams must be positive and price non-negative")
    return (grams * price_cents_per_kg + 999) // 1_000


def weight_variance_bp(target_grams: int, gathered_grams: int) -> int:
    """Gathered weight against target as signed basis points."""
    if target_grams < 1:
        raise ValidationError("target_grams must be positive")
    return (gathered_grams - target_grams) * 10_000 // target_grams


def furnace_fee_cents(minutes: int, skill: str, furnace_kind: str, capacity_kg: int) -> int:
    """Glory-hole time plus the furnace gas surcharge."""
    if skill not in HOURLY_CENTS:
        raise ValidationError(f"skill must be one of {', '.join(GLASS_SKILLS)}: {skill!r}")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if furnace_kind not in GAS_CENTS_PER_KG:
        raise ValidationError(f"furnace kind must be one of {', '.join(FURNACE_KINDS)}")
    return HOURLY_CENTS[skill] * minutes // 60 + GAS_CENTS_PER_KG[furnace_kind] * capacity_kg


def furnace_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a furnace booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "furnace booking")
    return int((ends - starts).total_seconds()) // 60


def wall_sound(kind: str, wall_mm_x10: int) -> bool:
    """Whether a tool wall still meets its kind's minimum."""
    if kind not in MIN_WALL_MM_X10:
        raise ValidationError(f"kind must be one of {', '.join(TOOL_KINDS)}: {kind!r}")
    return wall_mm_x10 >= MIN_WALL_MM_X10[kind]


def cullet_share_bp(cullet_grams: int, batch_grams: int) -> int:
    """Recycled cullet share of a batch in basis points."""
    if batch_grams < 1 or cullet_grams < 0 or cullet_grams > batch_grams:
        raise ValidationError("cullet grams must sit inside the batch weight")
    return cullet_grams * 10_000 // batch_grams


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
