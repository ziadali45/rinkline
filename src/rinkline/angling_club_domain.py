"""Domain layer for the angling club: waters, permits, weigh-ins.

Split from ``angling_club_services`` so the declarative half —
species points, specimen thresholds, bag limits, validators,
and specs — reads separately from the transactional services;
``angling_club`` wires the CLI. Fish are whole grams, fees
integer cents, water chemistry tenths and basis points.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

WATER_KINDS = ("lake", "river", "canal", "pond")
CATEGORIES = ("adult", "junior", "concession")
SPECIES = ("carp", "pike", "perch", "roach", "bream", "tench", "trout", "eel")
WATER_STATUSES = ("available", "closed", "resting", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PERMIT_STATUSES = ("active", "expired", "revoked")
MATCH_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
ENTRY_STATUSES = ("entered", "checked_in", "withdrawn")
# Points per kilogram by species: a kilo of roach is a harder
# day's work than a kilo of carp, and the table says so.
POINTS_PER_KG = {
    "carp": 10,
    "pike": 15,
    "perch": 20,
    "roach": 25,
    "bream": 12,
    "tench": 18,
    "trout": 22,
    "eel": 30,
}
# Specimen thresholds in grams: at or over, the fish is a
# specimen for the club book, whatever the match result.
SPECIMEN_GRAMS = {
    "carp": 9_000,
    "pike": 7_000,
    "perch": 1_200,
    "roach": 900,
    "bream": 3_500,
    "tench": 2_500,
    "trout": 2_000,
    "eel": 1_500,
}
# Bag limits per match entry; species absent here are unlimited
# by count and bounded only by the keepnet weight.
BAG_LIMITS = {"pike": 2, "eel": 1, "trout": 4}
KEEPNET_LIMIT_GRAMS = 25_000
# Permit day rates in cents by category, capped at a season.
DAY_RATE_CENTS = {"adult": 800, "junior": 300, "concession": 500}
SEASON_CAP_CENTS = {"adult": 12_000, "junior": 4_500, "concession": 7_500}
# Water chemistry a fishery must hold: dissolved oxygen and pH,
# both in tenths, checked at inspection.
OXYGEN_MIN_X10 = 50
PH_MIN_X10 = 65
PH_MAX_X10 = 85
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}


def catch_points(species: str, weight_grams: int) -> int:
    """Match points for one fish at its species rate per kilo."""
    if species not in POINTS_PER_KG:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return weight_grams * POINTS_PER_KG[species] // 1_000


def is_specimen(species: str, weight_grams: int) -> bool:
    """Whether a fish makes the specimen book for its species."""
    if species not in SPECIMEN_GRAMS:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    return weight_grams >= SPECIMEN_GRAMS[species]


def permit_days(starts_at: str, ends_at: str) -> int:
    """Whole permit days, part days counting as a day fished."""
    minutes = minutes_between(parse_ts(starts_at, "starts_at"), parse_ts(ends_at, "ends_at"))
    if minutes <= 0:
        raise ValidationError("permit ends_at must sit after starts_at")
    return int(minutes + 1_439) // 1_440


def permit_fee_cents(category: str, starts_at: str, ends_at: str) -> int:
    """Permit fee at the category day rate, capped at a season."""
    if category not in DAY_RATE_CENTS:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}: {category!r}")
    days = permit_days(starts_at, ends_at)
    return min(days * DAY_RATE_CENTS[category], SEASON_CAP_CENTS[category])


def water_chemistry_ok(oxygen_x10: int, ph_x10: int) -> bool:
    """Whether oxygen and pH sit inside the fishery's safe band."""
    return oxygen_x10 >= OXYGEN_MIN_X10 and PH_MIN_X10 <= ph_x10 <= PH_MAX_X10


def average_fish_grams(total_grams: int, fish_count: int) -> int:
    """Mean stocked fish weight in whole grams."""
    if fish_count < 1 or total_grams < 0:
        raise ValidationError("fish_count must be positive and total_grams not negative")
    return total_grams // fish_count


def _check_permit(store: Store, values: Record) -> None:
    member = store.get("angling_members", int(values["member_id"]))
    water = store.get("angling_waters", int(values["water_id"]))
    require_computed(
        values,
        "fee_cents",
        permit_fee_cents(str(member["category"]), str(values["starts_at"]), str(values["ends_at"])),
    )
    if not creating(values):
        return
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    if water["status"] != "available":
        raise ConflictError(f"water is {water['status']}")
    clash = store.overlapping(
        "angling_permits",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"member_id": int(values["member_id"]), "water_id": int(values["water_id"])},
        skip_statuses=("expired", "revoked"),
    )
    if clash is not None:
        raise ConflictError(f"member already holds permit #{clash['id']} then")


def _check_match(store: Store, values: Record) -> None:
    water = store.get("angling_waters", int(values["water_id"]))
    require_order(
        parse_ts(str(values["starts_at"]), "starts_at"),
        parse_ts(str(values["ends_at"]), "ends_at"),
        "angling match",
    )
    if creating(values) and water["status"] != "available":
        raise ConflictError(f"water is {water['status']}")


def _check_entry(store: Store, values: Record) -> None:
    match = store.get("angling_matches", int(values["match_id"]))
    member = store.get("angling_members", int(values["member_id"]))
    water = store.get("angling_waters", int(match["water_id"]))
    if int(values["peg_number"]) > int(water["pegs_count"]):
        raise ValidationError(f"peg_number exceeds the water's {water['pegs_count']} pegs")
    if not creating(values):
        return
    if match["status"] != "scheduled":
        raise ConflictError(f"match is {match['status']}; entries are closed")
    if member["status"] != "active":
        raise ConflictError(f"member {member['name']} is {member['status']}")
    live = ("entered", "checked_in")
    if store.count(
        "angling_entries",
        {"match_id": match["id"], "member_id": member["id"], "status": live},
    ):
        raise ConflictError("member is already entered in this match")
    if store.count(
        "angling_entries",
        {"match_id": match["id"], "peg_number": int(values["peg_number"]), "status": live},
    ):
        raise ConflictError(f"peg {values['peg_number']} is already drawn")


def _check_catch(store: Store, values: Record) -> None:
    entry = store.get("angling_entries", int(values["entry_id"]))
    species = str(values["species"])
    require_computed(values, "points", catch_points(species, int(values["weight_grams"])))
    require_computed(
        values, "specimen", 1 if is_specimen(species, int(values["weight_grams"])) else 0
    )
    if not creating(values):
        return
    if entry["status"] != "checked_in":
        raise ConflictError(f"entry is {entry['status']}; catches need check-in")
    limit = BAG_LIMITS.get(species)
    if limit is not None:
        caught = store.count(
            "angling_catches",
            {"entry_id": entry["id"], "species": species, "status": "recorded"},
        )
        if caught >= limit:
            raise ConflictError(f"bag limit for {species} is {limit}")
    held = store.sum_field(
        "angling_catches", "weight_grams", {"entry_id": entry["id"], "status": "recorded"}
    )
    if held + int(values["weight_grams"]) > KEEPNET_LIMIT_GRAMS:
        raise ConflictError(f"keepnet limit is {KEEPNET_LIMIT_GRAMS} g; already holding {held} g")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("angling_waters", int(values["water_id"]))
    passed = water_chemistry_ok(int(values["oxygen_x10"]), int(values["ph_x10"]))
    require_computed(values, "passed", 1 if passed else 0)


WATER_SPEC = spec(
    "angling_waters",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=WATER_KINDS),
    pegs_count=count(minimum=1, maximum=200),
    status=status("available", WATER_STATUSES),
    unique=("code",),
    transitions={
        "available": ("closed", "resting", "retired"),
        "closed": ("available", "retired"),
        "resting": ("available",),
    },
)
MEMBER_SPEC = spec(
    "angling_members",
    name=text(),
    category=text(choices=CATEGORIES),
    joined_at=stamp(),
    email=email("email"),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions=MEMBER_TRANSITIONS,
)
PERMIT_SPEC = spec(
    "angling_permits",
    member_id=ref(),
    water_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    status=status("active", PERMIT_STATUSES),
    transitions={"active": ("expired", "revoked")},
    validate=_check_permit,
)
MATCH_SPEC = spec(
    "angling_matches",
    water_id=ref(),
    title=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    entry_fee_cents=money(),
    status=status("scheduled", MATCH_STATUSES),
    transitions={
        "scheduled": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    validate=_check_match,
)
ENTRY_SPEC = spec(
    "angling_entries",
    match_id=ref(),
    member_id=ref(),
    peg_number=count(minimum=1, maximum=200),
    status=status("entered", ENTRY_STATUSES),
    transitions={"entered": ("checked_in", "withdrawn"), "checked_in": ("withdrawn",)},
    validate=_check_entry,
)
CATCH_SPEC = recorded_spec(
    "angling_catches",
    entry_id=ref(),
    species=text(choices=SPECIES),
    weight_grams=count(minimum=1, maximum=50_000),
    length_mm=count(minimum=10, maximum=2_000),
    caught_at=stamp(),
    returned=flag(),
    points=count(minimum=0, maximum=1_500),
    specimen=flag(),
    validate=_check_catch,
)
STOCKING_SPEC = recorded_spec(
    "angling_stockings",
    water_id=ref(),
    species=text(choices=SPECIES),
    fish_count=count(minimum=1, maximum=100_000),
    total_grams=count(minimum=1, maximum=10_000_000),
    supplier_name=text(),
    stocked_at=stamp(),
    cost_cents=money(),
)
INSPECTION_SPEC = recorded_spec(
    "angling_inspections",
    water_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    oxygen_x10=count(minimum=0, maximum=200),
    ph_x10=count(minimum=0, maximum=140),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)

SPECS = specs_of(
    WATER_SPEC,
    MEMBER_SPEC,
    PERMIT_SPEC,
    MATCH_SPEC,
    ENTRY_SPEC,
    CATCH_SPEC,
    STOCKING_SPEC,
    INSPECTION_SPEC,
)
