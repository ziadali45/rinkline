"""Falconry club: birds, weigh-ins, and flown quarry.

A bird flies only at its flying weight: the latest weigh-in must
sit within seven days before the flight and within five percent
of the bird's target weight, checked inside the flight
transaction so a stale or heavy bird is never flown on paper.
Deviation is exact basis points of target, truncated toward zero,
never float. A bird flies at most 180 minutes in one calendar
day, summed in SQL over the explicit day window. Keeper names
make the bird and flight registers manager-only; weighing and
flying are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating, specs_of

SPECIES = ("harris_hawk", "peregrine", "kestrel", "goshawk", "barn_owl")
QUARRY_KINDS = ("rabbit", "pigeon", "corvid", "pheasant", "none")
OUTCOMES = ("caught", "missed", "no_quarry")
MAX_DEVIATION_BP = 500
WEIGH_IN_DAYS = 7
MAX_DAILY_MINUTES = 180
MAX_FLIGHT_MINUTES = 120


def deviation_bp(weight_grams: int, target_grams: int) -> int:
    """Signed deviation from target in basis points, toward zero."""
    if target_grams < 1:
        raise ValidationError("target_grams must be positive")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    diff = weight_grams - target_grams
    magnitude = abs(diff) * 10_000 // target_grams
    return magnitude if diff >= 0 else -magnitude


def fit_to_fly(weight_grams: int, target_grams: int) -> bool:
    """Whether a weigh-in sits inside the five percent band."""
    return abs(deviation_bp(weight_grams, target_grams)) <= MAX_DEVIATION_BP


def _check_flight(store: Store, values: Record) -> None:
    if creating(values):
        bird = store.get("falconry_birds", int(values["bird_id"]))
        if bird["status"] != "active":
            raise ConflictError(f"bird {bird['code']} is {bird['status']}")
        if values["outcome"] == "caught" and values["quarry_kind"] == "none":
            raise ValidationError("a caught flight needs a quarry kind")


BIRD_SPEC = spec(
    "falconry_birds",
    code=text(max_length=20),
    species=text(choices=SPECIES),
    keeper_name=text(max_length=80),
    target_weight_grams=count(minimum=50, maximum=5_000),
    status=status("active", ("active", "resting", "retired")),
    unique=("code",),
    transitions={"active": ("resting", "retired"), "resting": ("active", "retired")},
)
WEIGH_SPEC = spec(
    "falconry_weigh_ins",
    bird_id=ref(),
    weighed_at=stamp(),
    weight_grams=count(minimum=50, maximum=5_000),
    status=status("recorded", ("recorded",)),
)
FLIGHT_SPEC = spec(
    "falconry_flights",
    bird_id=ref(),
    flown_at=stamp(),
    minutes=count(minimum=1, maximum=MAX_FLIGHT_MINUTES),
    quarry_kind=text(choices=QUARRY_KINDS),
    outcome=text(choices=OUTCOMES),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_flight,
)
SPECS = specs_of(BIRD_SPEC, WEIGH_SPEC, FLIGHT_SPEC)


# -- service layer ---------------------------------------------------
def add_bird(
    store: Store, code: str, species: str, keeper_name: str, target_weight_grams: int
) -> Record:
    """Register a bird with its target flying weight in grams."""
    return store.add(
        "falconry_birds",
        code=code,
        species=species,
        keeper_name=keeper_name,
        target_weight_grams=target_weight_grams,
    )


def weigh_bird(store: Store, bird_id: int, weighed_at: str, weight_grams: int) -> Record:
    """Record a weigh-in; the deviation verdict rides on the row."""
    parse_ts(weighed_at, "weighed_at")
    with store.transaction():
        bird = store.get("falconry_birds", bird_id)
        if bird["status"] == "retired":
            raise ConflictError(f"bird {bird['code']} is retired")
        entry = store.add(
            "falconry_weigh_ins", bird_id=bird_id, weighed_at=weighed_at, weight_grams=weight_grams
        )
    entry["deviation_bp"] = deviation_bp(weight_grams, int(bird["target_weight_grams"]))
    entry["fit_to_fly"] = fit_to_fly(weight_grams, int(bird["target_weight_grams"]))
    return entry


def log_flight(
    store: Store, bird_id: int, flown_at: str, minutes: int, quarry_kind: str, outcome: str
) -> Record:
    """Fly a bird whose latest weigh-in is fresh and in band.

    The weigh-in, the daily minute cap, and the insert share one
    transaction; the day total is a bound SQL sum over the
    explicit calendar day, never a loaded flight history.
    """
    flown = parse_ts(flown_at, "flown_at")
    with store.transaction():
        bird = store.get("falconry_birds", bird_id)
        if bird["status"] != "active":
            raise ConflictError(f"bird {bird['code']} is {bird['status']}")
        latest = store.latest("falconry_weigh_ins", where={"bird_id": bird_id}, order="weighed_at")
        if latest is None:
            raise ConflictError(f"bird {bird['code']} has no weigh-in")
        weighed = parse_ts(str(latest["weighed_at"]))
        if weighed > flown or flown - weighed > timedelta(days=WEIGH_IN_DAYS):
            raise ConflictError(f"bird {bird['code']} weigh-in is stale at {flown_at}")
        if not fit_to_fly(int(latest["weight_grams"]), int(bird["target_weight_grams"])):
            raise ConflictError(f"bird {bird['code']} is outside its flying-weight band")
        day_start = flown.replace(hour=0, minute=0, second=0, microsecond=0)
        flown_today = store.sum_between(
            "falconry_flights",
            "minutes",
            "flown_at",
            day_start,
            day_start + timedelta(days=1),
            {"bird_id": bird_id, "status": "recorded"},
        )
        if flown_today + minutes > MAX_DAILY_MINUTES:
            raise ConflictError(
                f"bird {bird['code']} would fly {flown_today + minutes} minutes that day"
            )
        entry = store.add(
            "falconry_flights",
            bird_id=bird_id,
            flown_at=flown_at,
            minutes=minutes,
            quarry_kind=quarry_kind,
            outcome=outcome,
        )
    entry["minutes_today"] = flown_today + minutes
    return entry


def falconry_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Birds, flights, minutes, and catches in a window."""
    window = store.window(start, end)
    return {
        "active_birds": store.count("falconry_birds", {"status": "active"}),
        "flights": window.count("falconry_flights", "flown_at", status="recorded"),
        "flight_minutes": window.total(
            "falconry_flights", "minutes", "flown_at", status="recorded"
        ),
        "catches": window.count(
            "falconry_flights", "flown_at", status="recorded", outcome="caught"
        ),
        "flights_by_quarry": window.groups(
            "falconry_flights", "quarry_kind", QUARRY_KINDS, "flown_at"
        ),
        "weigh_ins": window.count("falconry_weigh_ins", "weighed_at"),
    }


def quote_falconry(weight_grams: int, target_grams: int) -> Record:
    """Deviation and fit verdict for a planned weigh-in."""
    return {
        "deviation_bp": deviation_bp(weight_grams, target_grams),
        "fit_to_fly": fit_to_fly(weight_grams, target_grams),
        "max_deviation_bp": MAX_DEVIATION_BP,
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(species=SPECIES, quarry_kinds=QUARRY_KINDS, outcomes=OUTCOMES)
list_birds = commands.lister("falconry_birds", order="code", filters=("species", "status"))
list_flights = commands.lister("falconry_flights", filters=("outcome", "status"))
bird_add = commands.delegate(add_bird, "code", "species", "keeper_name", "target_weight_grams:int")
bird_rest = commands.transitioner("falconry_birds", "resting")
bird_retire = commands.transitioner("falconry_birds", "retired")
weigh = commands.delegate(weigh_bird, "bird_id:int", "weighed_at", "weight_grams:int")
flight = commands.delegate(
    log_flight, "bird_id:int", "flown_at", "minutes:int", "quarry_kind", "outcome"
)
quote = commands.calculator(quote_falconry, "weight_grams:int", "target_grams:int")
summary = commands.delegate(falconry_summary, "window")

COMMANDS = commands.registry(
    "falconry",
    ("catalogue", "Species, quarry, and outcomes.", catalogue),
    ("quote", "Flying-weight deviation verdict.", quote),
    ("birds", "Birds with keeper names (manager).", list_birds),
    ("flights", "Flight register (manager).", list_flights),
    ("bird-add", "Register a bird (manager).", bird_add),
    ("bird-rest", "Rest a bird (manager).", bird_rest),
    ("bird-retire", "Retire a bird (manager).", bird_retire),
    ("summary", "Falconry summary (manager).", summary),
    ("weigh", "Record a weigh-in.", weigh),
    ("flight", "Log a flight.", flight),
)
