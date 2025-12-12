"""Domain layer for the sailing club: boats, races, handicaps.

Split from ``sailing_club_services`` so the declarative half —
corrected times, boat speed, inspection marks, validators, and
specs — reads separately from the transactional services;
``sailing_club`` wires the CLI. Distances are tenths of a
nautical mile, sail areas tenths of a square metre, handicaps
basis points, and money integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BOAT_CLASSES = ("dinghy", "keelboat", "catamaran", "trimaran")
LEVELS = ("novice", "competent", "racing")
SAIL_KINDS = ("main", "jib", "genoa", "spinnaker")
BOAT_STATUSES = ("ready", "maintenance", "laid_up", "retired")
SAILING_MEMBER_STATUSES = ("active", "suspended", "left")
SAILING_BOOKING_STATUSES = ("booked", "checked_out", "returned", "cancelled", "no_show")
RACE_STATUSES = ("scheduled", "sailed", "abandoned")
ENTRY_STATUSES = ("entered", "finished", "retired", "disqualified")
SAIL_STATUSES = ("in_use", "repair", "retired")
MOORING_STATUSES = ("free", "occupied", "maintenance", "retired")
# Boat hire per hour in cents by class; a catamaran's twin
# hulls and trampoline cost more to keep than a dinghy.
HOURLY_CENTS = {"dinghy": 1_800, "keelboat": 3_600, "catamaran": 4_200, "trimaran": 4_800}
# Novices hire with an instructor aboard, priced into the fee.
LEVEL_SURCHARGE_BP = {"novice": 2_500, "competent": 0, "racing": -1_000}
# Portsmouth-style handicap in basis points by class: corrected
# time is elapsed scaled down for slower classes.
HANDICAP_BP = {"dinghy": 11_500, "keelboat": 9_800, "catamaran": 8_500, "trimaran": 8_000}
# Minimum crew by class before a boat may leave the pontoon.
MIN_CREW = {"dinghy": 1, "keelboat": 2, "catamaran": 2, "trimaran": 3}
# Rig tension window in basis points of breaking strain; slack
# rigs pump, bar-tight rigs pull the mast through the deck.
RIG_TENSION_WINDOW_BP = (1_200, 2_500)
# Sail repair cost per square decimetre of patch in cents by
# kind; spinnaker cloth is dear and tears run long.
PATCH_CENTS_PER_DM2 = {"main": 90, "jib": 75, "genoa": 85, "spinnaker": 140}
# Points for finishing places in a club series, first down.
PLACE_POINTS = (10, 8, 6, 5, 4, 3, 2, 1)
BOAT_TRANSITIONS = {
    "ready": ("maintenance", "laid_up", "retired"),
    "maintenance": ("ready", "laid_up", "retired"),
    "laid_up": ("ready", "maintenance", "retired"),
}
SAILING_MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}
SAILING_BOOKING_TRANSITIONS = {
    "booked": ("checked_out", "cancelled", "no_show"),
    "checked_out": ("returned",),
}
RACE_TRANSITIONS = {"scheduled": ("sailed", "abandoned")}
ENTRY_TRANSITIONS = {"entered": ("finished", "retired", "disqualified")}
SAIL_TRANSITIONS = {"in_use": ("repair", "retired"), "repair": ("in_use", "retired")}
MOORING_TRANSITIONS = {
    "free": ("occupied", "maintenance", "retired"),
    "occupied": ("free", "maintenance"),
    "maintenance": ("free", "retired"),
}


def corrected_seconds(boat_class: str, elapsed_seconds: int) -> int:
    """Handicap-corrected race time, exact seconds."""
    if boat_class not in HANDICAP_BP:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    if elapsed_seconds < 1:
        raise ValidationError("elapsed_seconds must be positive")
    return elapsed_seconds * 10_000 // HANDICAP_BP[boat_class]


def speed_knots_x100(course_nm_x10: int, elapsed_seconds: int) -> int:
    """Average speed over a course in hundredths of a knot."""
    if course_nm_x10 < 1 or elapsed_seconds < 1:
        raise ValidationError("course and elapsed time must be positive")
    return course_nm_x10 * 360_000 // (elapsed_seconds * 10)


def place_points(place: int) -> int:
    """Series points for a finishing place, zero past eighth."""
    if place < 1:
        raise ValidationError("place must be positive")
    return PLACE_POINTS[place - 1] if place <= len(PLACE_POINTS) else 0


def crew_ok(boat_class: str, crew: int) -> bool:
    """Whether a crew meets the class minimum to sail."""
    if boat_class not in MIN_CREW:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    return crew >= MIN_CREW[boat_class]


def rig_ok(tension_bp: int) -> bool:
    """Whether rig tension sits inside the safe window."""
    low, high = RIG_TENSION_WINDOW_BP
    return low <= tension_bp <= high


def patch_cost_cents(kind: str, patch_dm2: int) -> int:
    """Cost of a sail patch by cloth kind and area."""
    if kind not in PATCH_CENTS_PER_DM2:
        raise ValidationError(f"kind must be one of {', '.join(SAIL_KINDS)}: {kind!r}")
    if patch_dm2 < 1:
        raise ValidationError("patch_dm2 must be positive")
    return PATCH_CENTS_PER_DM2[kind] * patch_dm2


def boat_fee_cents(minutes: int, boat_class: str, level: str) -> int:
    """Boat hire by class, adjusted for the skipper's level."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if boat_class not in HOURLY_CENTS:
        raise ValidationError(f"class must be one of {', '.join(BOAT_CLASSES)}: {boat_class!r}")
    if level not in LEVEL_SURCHARGE_BP:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}: {level!r}")
    base = HOURLY_CENTS[boat_class] * minutes // 60
    return base * (10_000 + LEVEL_SURCHARGE_BP[level]) // 10_000


def boat_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a boat booking runs, order refused."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "boat booking")
    return int((ends - starts).total_seconds()) // 60


def _check_booking(store: Store, values: Record) -> None:
    boat = store.get("sailing_boats", int(values["boat_id"]))
    member = store.get("sailing_members", int(values["member_id"]))
    minutes = boat_minutes(str(values["starts_at"]), str(values["ends_at"]))
    fee = boat_fee_cents(minutes, str(boat["boat_class"]), str(member["level"]))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if boat["status"] != "ready":
        raise ConflictError(f"boat is {boat['status']}")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    if not crew_ok(str(boat["boat_class"]), int(values["crew"])):
        raise ConflictError(
            f"{boat['boat_class']} needs crew of {MIN_CREW[str(boat['boat_class'])]}"
        )
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (("boat_id", "boat"), ("member_id", "member")):
        clash = store.overlapping(
            "sailing_bookings", starts, ends, where={field: int(values[field])}
        )
        if clash is not None:
            raise ConflictError(f"{label} already booked in booking #{clash['id']} then")


def _check_entry(store: Store, values: Record) -> None:
    race = store.get("sailing_races", int(values["race_id"]))
    boat = store.get("sailing_boats", int(values["boat_id"]))
    store.get("sailing_members", int(values["helm_id"]))
    if creating(values) and race["status"] != "scheduled":
        raise ConflictError(f"race is {race['status']}")
    if creating(values) and str(boat["boat_class"]) != str(race["boat_class"]):
        raise ValidationError("boat class does not match the race")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("sailing_boats", int(values["boat_id"]))
    require_computed(values, "passed", 1 if rig_ok(int(values["rig_tension_bp"])) else 0)


def _check_repair(store: Store, values: Record) -> None:
    sail = store.get("sailing_sails", int(values["sail_id"]))
    cost = patch_cost_cents(str(sail["kind"]), int(values["patch_dm2"]))
    require_computed(values, "cost_cents", cost)


BOAT_SPEC = spec(
    "sailing_boats",
    code=text(max_length=20),
    name=text(max_length=60),
    boat_class=text(choices=BOAT_CLASSES),
    sail_area_m2_x10=count(minimum=10, maximum=5_000),
    status=status("ready", BOAT_STATUSES),
    unique=("code",),
    transitions=BOAT_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "sailing_members",
    name=text(),
    email=email("email"),
    level=text(choices=LEVELS),
    joined_at=stamp(),
    status=status("active", SAILING_MEMBER_STATUSES),
    transitions=SAILING_MEMBER_TRANSITIONS,
    unique=("email",),
)
BOOKING_SPEC = spec(
    "sailing_bookings",
    boat_id=ref(),
    member_id=ref(),
    starts_at=stamp(),
    crew=count(minimum=1, maximum=30),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("booked", SAILING_BOOKING_STATUSES),
    validate=_check_booking,
    transitions=SAILING_BOOKING_TRANSITIONS,
)
RACE_SPEC = spec(
    "sailing_races",
    title=text(max_length=80),
    boat_class=text(choices=BOAT_CLASSES),
    starts_at=stamp(),
    ends_at=stamp(),
    course_nm_x10=count(minimum=1, maximum=10_000),
    status=status("scheduled", RACE_STATUSES),
    transitions=RACE_TRANSITIONS,
)
ENTRY_SPEC = spec(
    "sailing_entries",
    race_id=ref(),
    boat_id=ref(),
    helm_id=ref(),
    elapsed_seconds=count(minimum=0, maximum=1_000_000, default=0),
    corrected_seconds=count(minimum=0, maximum=1_000_000, default=0),
    status=status("entered", ENTRY_STATUSES),
    transitions=ENTRY_TRANSITIONS,
    validate=_check_entry,
)
INSPECTION_SPEC = recorded_spec(
    "sailing_inspections",
    boat_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    rig_tension_bp=count(minimum=0, maximum=10_000),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)
SAIL_SPEC = spec(
    "sailing_sails",
    code=text(max_length=20),
    boat_id=ref(),
    kind=text(choices=SAIL_KINDS),
    area_m2_x10=count(minimum=10, maximum=5_000),
    status=status("in_use", SAIL_STATUSES),
    unique=("code",),
    transitions=SAIL_TRANSITIONS,
)
REPAIR_SPEC = recorded_spec(
    "sailing_repairs",
    sail_id=ref(),
    repaired_at=stamp(),
    repairer_name=text(),
    patch_dm2=count(minimum=1, maximum=10_000),
    cost_cents=money(),
    validate=_check_repair,
)
MOORING_SPEC = spec(
    "sailing_moorings",
    code=text(max_length=20),
    name=text(max_length=60),
    depth_m_x10=count(minimum=1, maximum=500),
    status=status("free", MOORING_STATUSES),
    unique=("code",),
    transitions=MOORING_TRANSITIONS,
)
OUTING_SPEC = recorded_spec(
    "sailing_outings",
    boat_id=ref(),
    member_id=ref(),
    departed_at=stamp(),
    returned_at=stamp(),
    distance_nm_x10=count(minimum=0, maximum=10_000),
)

ASSIGNMENT_STATUSES = ("active", "released")


def _check_assignment(store: Store, values: Record) -> None:
    mooring = store.get("sailing_moorings", int(values["mooring_id"]))
    store.get("sailing_boats", int(values["boat_id"]))
    if not creating(values):
        return
    if mooring["status"] != "free":
        raise ConflictError(f"mooring is {mooring['status']}")
    active = store.count(
        "sailing_mooring_assignments",
        {"boat_id": int(values["boat_id"]), "status": "active"},
    )
    if active:
        raise ConflictError("boat already holds an active mooring")


ASSIGNMENT_SPEC = spec(
    "sailing_mooring_assignments",
    mooring_id=ref(),
    boat_id=ref(),
    assigned_at=stamp(),
    status=status("active", ASSIGNMENT_STATUSES),
    transitions={"active": ("released",)},
    validate=_check_assignment,
)

SPECS = specs_of(
    BOAT_SPEC,
    MEMBER_SPEC,
    BOOKING_SPEC,
    RACE_SPEC,
    ENTRY_SPEC,
    INSPECTION_SPEC,
    SAIL_SPEC,
    REPAIR_SPEC,
    MOORING_SPEC,
    OUTING_SPEC,
    ASSIGNMENT_SPEC,
)
