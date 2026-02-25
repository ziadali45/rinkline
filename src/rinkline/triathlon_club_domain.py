"""Domain layer for triathlon_club.

Constants and rules: race distances, wetsuit verdicts from
water temperature in tenths, wave bands, exact entry fees,
split order and pace sanity, validators, and specs. The
transactional half lives in ``triathlon_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

DISTANCE_CLASSES = ("sprint", "olympic", "half", "full")
LEGS = ("swim", "t1", "bike", "t2", "run")
PENALTY_KINDS = ("drafting", "littering", "course_cut", "mount_line")
# Standard leg distances in metres, by class: swim, bike, run.
CLASS_METRES = {
    "sprint": (750, 20_000, 5_000),
    "olympic": (1_500, 40_000, 10_000),
    "half": (1_900, 90_000, 21_100),
    "full": (3_800, 180_000, 42_200),
}
BASE_FEE_CENTS = {"sprint": 4_500, "olympic": 7_500, "half": 14_000, "full": 28_000}
# Fee share in basis points by age group; juniors and veterans
# race at a discount the entry fee derives, never a typed price.
AGE_GROUP_BP = {"junior": 5_000, "senior": 10_000, "veteran": 7_500}
AGE_GROUPS = tuple(AGE_GROUP_BP)
PENALTY_SECONDS = {"drafting": 300, "littering": 60, "course_cut": 600, "mount_line": 30}
REFUND_TIERS = ((24 * 30, 9_000), (24 * 7, 5_000), (24, 2_500))
# Wetsuit lines in tenths of a degree Celsius.
WETSUIT_MANDATORY_TENTHS = 160
WETSUIT_FORBIDDEN_TENTHS = 245
# Fastest believable pace per leg, seconds per kilometre; a
# split quicker than this is a timing-mat error, not a record.
MIN_PACE_SECONDS_PER_KM = {"swim": 600, "bike": 60, "run": 150}
MAX_WAVE = 12


def _class(distance_class: str) -> str:
    if distance_class not in DISTANCE_CLASSES:
        raise ValidationError(f"distance_class must be one of {', '.join(DISTANCE_CLASSES)}")
    return distance_class


def age_group(birth_year: int, race_year: int) -> str:
    """Age group from explicit years; nobody ages by the clock here."""
    age = race_year - birth_year
    if age < 14 or age > 100:
        raise ValidationError(f"age {age} sits outside the club's racing range")
    if age < 20:
        return "junior"
    return "veteran" if age >= 50 else "senior"


def entry_fee_cents(distance_class: str, group: str) -> int:
    """Exact entry fee: class base at the age group's share."""
    if group not in AGE_GROUP_BP:
        raise ValidationError(f"age_group must be one of {', '.join(AGE_GROUPS)}")
    return BASE_FEE_CENTS[_class(distance_class)] * AGE_GROUP_BP[group] // 10_000


def wetsuit_verdict(water_temp_tenths_c: int) -> str:
    """``mandatory``, ``optional``, or ``forbidden`` from tenths."""
    if water_temp_tenths_c < 0 or water_temp_tenths_c > 400:
        raise ValidationError("water_temp_tenths_c sits outside open-water range")
    if water_temp_tenths_c < WETSUIT_MANDATORY_TENTHS:
        return "mandatory"
    if water_temp_tenths_c > WETSUIT_FORBIDDEN_TENTHS:
        return "forbidden"
    return "optional"


def wave_for_swim(predicted_swim_seconds: int, swim_m: int) -> int:
    """Start wave from predicted swim pace, fastest water first.

    Bands are seconds per 100 m: under 100 leads in wave one,
    each further ten seconds per 100 m starts one wave later,
    and nobody is seeded past the last wave the lake holds.
    """
    if predicted_swim_seconds < 1 or swim_m < 1:
        raise ValidationError("predicted swim and distance must be positive")
    per_hundred = predicted_swim_seconds * 100 // swim_m
    return min(MAX_WAVE, max(1, (per_hundred - 100) // 10 + 1))


def leg_metres(distance_class: str, leg: str) -> int:
    """Metres one timed leg covers; transitions cover none."""
    swim_m, bike_m, run_m = CLASS_METRES[_class(distance_class)]
    return {"swim": swim_m, "bike": bike_m, "run": run_m}.get(leg, 0)


def pace_seconds_per_km(leg: str, seconds: int, distance_class: str) -> int:
    """Exact pace for a distance leg, rounded up to whole seconds."""
    metres = leg_metres(distance_class, leg)
    if metres == 0:
        raise ValidationError(f"leg {leg} has no distance to pace")
    if seconds < 1:
        raise ValidationError("seconds must be positive")
    return -(-seconds * 1_000 // metres)


def split_believable(leg: str, seconds: int, distance_class: str) -> bool:
    """Whether a split sits at or slower than the believable floor."""
    if leg in ("t1", "t2"):
        return 10 <= seconds <= 3_600
    return pace_seconds_per_km(leg, seconds, distance_class) >= MIN_PACE_SECONDS_PER_KM[leg]


def penalty_seconds(kind: str) -> int:
    """Exact seconds one penalty kind adds to a finish time."""
    try:
        return PENALTY_SECONDS[kind]
    except KeyError:
        raise ValidationError(f"penalty kind must be one of {', '.join(PENALTY_KINDS)}") from None


def withdrawal_refund_cents(fee: int, starts_at: str, withdrawn_at: str) -> int:
    """Notice-ladder refund for a withdrawn entry, exact cents."""
    return notice_refund_cents(fee, starts_at, withdrawn_at, REFUND_TIERS)


def _check_race(_store: Store, values: Record) -> None:
    wetsuit_verdict(int(values["water_temp_tenths_c"]))
    swim_m, bike_m, run_m = CLASS_METRES[_class(str(values["distance_class"]))]
    stated = (int(values["swim_m"]), int(values["bike_m"]), int(values["run_m"]))
    if stated != (swim_m, bike_m, run_m):
        raise ValidationError(
            f"a {values['distance_class']} race is {swim_m}/{bike_m}/{run_m} m, not {stated}"
        )


def _check_entry(store: Store, values: Record) -> None:
    race = store.get("triathlon_races", int(values["race_id"]))
    require_computed(
        values,
        "fee_cents",
        entry_fee_cents(str(race["distance_class"]), str(values["age_group"])),
    )
    if creating(values):
        if race["status"] not in ("planned", "open"):
            raise ConflictError(f"race {race['code']} is {race['status']}")
        same = store.count(
            "triathlon_entries",
            {
                "race_id": int(values["race_id"]),
                "athlete_name": values["athlete_name"],
                "status": ("entered", "finished"),
            },
        )
        if same:
            raise ConflictError(f"{values['athlete_name']} already entered {race['code']}")


def _check_split(store: Store, values: Record) -> None:
    if not creating(values):
        return
    entry = store.get("triathlon_entries", int(values["entry_id"]))
    race = store.get("triathlon_races", int(entry["race_id"]))
    leg = str(values["leg"])
    if not split_believable(leg, int(values["seconds"]), str(race["distance_class"])):
        raise ValidationError(f"a {leg} split of {values['seconds']}s is not believable")
    prior = LEGS[: LEGS.index(leg)]
    recorded = (
        store.count(
            "triathlon_splits",
            {"entry_id": int(values["entry_id"]), "leg": prior, "status": "recorded"},
        )
        if prior
        else 0
    )
    if recorded != len(prior):
        raise ConflictError(f"leg {leg} recorded before its earlier legs")
    duplicate = store.count(
        "triathlon_splits",
        {"entry_id": int(values["entry_id"]), "leg": leg, "status": "recorded"},
    )
    if duplicate:
        raise ConflictError(f"leg {leg} already recorded for entry #{entry['id']}")


# Leg cutoffs in seconds by class: swim, bike, and run clocks
# after which an athlete is pulled from the course.
CUTOFF_SECONDS = {
    "sprint": (1_800, 5_400, 3_600),
    "olympic": (3_600, 9_000, 5_400),
    "half": (4_500, 19_800, 10_800),
    "full": (8_100, 37_800, 21_600),
}


def cutoff_seconds(distance_class: str, leg: str) -> int:
    """Course cutoff for one distance leg, exact seconds."""
    swim, bike, run = CUTOFF_SECONDS[_class(distance_class)]
    cutoffs = {"swim": swim, "bike": bike, "run": run}
    if leg not in cutoffs:
        raise ValidationError(f"leg {leg} carries no cutoff")
    return cutoffs[leg]


def within_cutoff(distance_class: str, leg: str, seconds: int) -> bool:
    """Whether a leg split beats its course cutoff."""
    if seconds < 1:
        raise ValidationError("seconds must be positive")
    return seconds <= cutoff_seconds(distance_class, leg)


def finish_clock(total_seconds: int) -> str:
    """Render a finish total as ``h:mm:ss`` by exact division."""
    if total_seconds < 0:
        raise ValidationError("total_seconds cannot be negative")
    hours, remainder = divmod(total_seconds, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


RACE_SPEC = spec(
    "triathlon_races",
    code=text(max_length=20),
    name=text(max_length=80),
    distance_class=text(choices=DISTANCE_CLASSES),
    starts_at=stamp(),
    swim_m=count(minimum=100, maximum=10_000),
    bike_m=count(minimum=1_000, maximum=300_000),
    run_m=count(minimum=1_000, maximum=60_000),
    wave_capacity=count(minimum=1, maximum=500),
    water_temp_tenths_c=count(minimum=0, maximum=400),
    status=status("planned", ("planned", "open", "closed", "completed", "cancelled")),
    unique=("code",),
    transitions={
        "planned": ("open", "cancelled"),
        "open": ("closed", "cancelled"),
        "closed": ("completed",),
    },
    validate=_check_race,
)
ENTRY_SPEC = spec(
    "triathlon_entries",
    race_id=ref(),
    athlete_name=text(max_length=80),
    age_group=text(choices=AGE_GROUPS),
    wave=count(minimum=1, maximum=MAX_WAVE),
    fee_cents=money(),
    refund_cents=money(default=0),
    total_seconds=count(minimum=0, maximum=200_000, default=0),
    status=status("entered", ("entered", "withdrawn", "finished", "dnf", "dns")),
    transitions={"entered": ("withdrawn", "finished", "dnf", "dns")},
    validate=_check_entry,
)
SPLIT_SPEC = spec(
    "triathlon_splits",
    entry_id=ref(),
    leg=text(choices=LEGS),
    seconds=count(minimum=1, maximum=100_000),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_split,
)
PENALTY_SPEC = spec(
    "triathlon_penalties",
    entry_id=ref(),
    kind=text(choices=PENALTY_KINDS),
    seconds=count(minimum=1, maximum=3_600),
    official_name=text(max_length=80),
    issued_at=stamp(),
    status=status("issued", ("issued", "served", "overturned")),
    transitions={"issued": ("served", "overturned")},
)


def quote_triathlon(distance_class: str, birth_year: int, race_year: int) -> Record:
    """Exact entry fee and age group for a stated race year."""
    group = age_group(birth_year, race_year)
    return {
        "distance_class": distance_class,
        "age_group": group,
        "fee_cents": entry_fee_cents(distance_class, group),
        "metres": CLASS_METRES[distance_class],
    }


SPECS = specs_of(RACE_SPEC, ENTRY_SPEC, SPLIT_SPEC, PENALTY_SPEC)
