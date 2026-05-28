"""Domain layer for athletics_club.

Constants and rules: track and field events with opposite mark
directions, exact points from a stated reference mark, the
two-metres-per-second wind legality line, reaction-time false
starts, fees, validators, and specs. Marks are centiseconds on
the track and millimetres in the field, always whole numbers.
The transactional half lives in ``athletics_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

EVENTS = ("sprint_100", "sprint_200", "middle_800", "long_jump", "shot_put")
TRACK_EVENTS = ("sprint_100", "sprint_200", "middle_800")
FIELD_EVENTS = ("long_jump", "shot_put")
CATEGORIES = ("senior", "under_20", "under_17", "masters")
SURFACES = ("synthetic", "cinder", "grass")
# Reference mark and points slope per event. Track marks are
# centiseconds and lower is better; field marks are millimetres
# and higher is better. Points are the distance past the
# reference, scaled exactly and floored, never negative.
REFERENCE_MARK = {
    "sprint_100": 1_500,
    "sprint_200": 3_200,
    "middle_800": 15_000,
    "long_jump": 4_000,
    "shot_put": 8_000,
}
POINTS_NUMERATOR = {
    "sprint_100": 4,
    "sprint_200": 2,
    "middle_800": 1,
    "long_jump": 1,
    "shot_put": 1,
}
POINTS_DENOMINATOR = {
    "sprint_100": 1,
    "sprint_200": 1,
    "middle_800": 10,
    "long_jump": 5,
    "shot_put": 10,
}
# A following wind above 2.0 m/s makes a sprint or jump mark
# wind-assisted: it still places, but it is no record.
WIND_LIMIT_TENTHS = 20
# Reaction under a tenth of a second is anticipation, not a
# start: the gun has not been heard yet.
FALSE_START_REACTION_MS = 100
FIELD_ATTEMPTS = 3
MEMBER_KINDS = ("member", "guest", "junior")
ENTRY_FEE_CENTS = {"member": 900, "guest": 1_500, "junior": 500}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
# Qualifying points by category: the same event points scale
# for everyone, and the line an athlete must reach is stated
# per category so a masters qualifier is not judged as a senior.
QUALIFYING_POINTS = {"senior": 800, "under_20": 650, "under_17": 500, "masters": 450}


def attempts_allowed(event_kind: str) -> int:
    """One race on the track, three attempts in the field."""
    if event_kind not in EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(EVENTS)}")
    return FIELD_ATTEMPTS if event_kind in FIELD_EVENTS else 1


def event_points(event_kind: str, mark: int) -> int:
    """Exact points for a mark against the event reference.

    A track mark at the reference scores nothing and every
    centisecond under it earns; a field mark earns for every
    millimetre past the reference. Worse than the reference is
    zero points, not a debt carried into the team total.
    """
    if event_kind not in EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(EVENTS)}")
    if mark <= 0:
        raise ValidationError("mark must be positive")
    reference = REFERENCE_MARK[event_kind]
    margin = reference - mark if event_kind in TRACK_EVENTS else mark - reference
    if margin <= 0:
        return 0
    return margin * POINTS_NUMERATOR[event_kind] // POINTS_DENOMINATOR[event_kind]


def wind_legal(event_kind: str, wind_tenths: int) -> bool:
    """Whether a mark can stand as a record in this wind.

    The limit binds the short sprints and the long jump; the
    800 metres and the shot are not wind-read at all, so any
    stated reading is legal there and usually means calm.
    """
    if event_kind not in EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(EVENTS)}")
    if event_kind in ("middle_800", "shot_put"):
        return True
    return wind_tenths <= WIND_LIMIT_TENTHS


def is_false_start(reaction_ms: int) -> bool:
    """Reaction under a tenth of a second anticipates the gun."""
    if reaction_ms < 0:
        raise ValidationError("reaction_ms cannot be negative")
    return reaction_ms < FALSE_START_REACTION_MS


def better_mark(event_kind: str, current: int, candidate: int) -> int:
    """The better of two marks, direction by event; zero is none."""
    if event_kind not in EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(EVENTS)}")
    if current == 0:
        return candidate
    if candidate == 0:
        return current
    if event_kind in TRACK_EVENTS:
        return min(current, candidate)
    return max(current, candidate)


def entry_fee_cents(member_kind: str) -> int:
    """Exact event entry fee by member kind."""
    if member_kind not in MEMBER_KINDS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return ENTRY_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when an athlete withdraws, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_entry(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if not creating(values):
        return
    meet = store.get("ath_meets", int(values["meet_id"]))
    if meet["status"] not in ("scheduled", "competing"):
        raise ConflictError(f"meet {meet['code']} is {meet['status']}")
    athlete = store.get("ath_athletes", int(values["athlete_id"]))
    if athlete["status"] != "active":
        raise ConflictError(f"athlete {athlete['code']} is {athlete['status']}")
    duplicate = store.count(
        "ath_entries",
        {
            "meet_id": int(values["meet_id"]),
            "athlete_id": int(values["athlete_id"]),
            "event_kind": str(values["event_kind"]),
        },
        exclude={"status": "withdrawn"},
    )
    if duplicate:
        raise ConflictError(f"athlete {athlete['code']} already entered the {values['event_kind']}")


def _check_result(store: Store, values: Record) -> None:
    entry = store.get("ath_entries", int(values["entry_id"]))
    event_kind = str(entry["event_kind"])
    require_computed(values, "points", event_points(event_kind, int(values["mark"])))
    legal = 1 if wind_legal(event_kind, int(values["wind_tenths"])) else 0
    require_computed(values, "wind_legal", legal)
    if not creating(values):
        return
    if entry["status"] != "entered":
        raise ConflictError(f"entry #{entry['id']} is {entry['status']}")
    taken = store.count("ath_results", {"entry_id": int(values["entry_id"]), "status": "recorded"})
    if int(values["attempt_number"]) != taken + 1:
        raise ValidationError(f"next attempt is number {taken + 1}")
    if taken >= attempts_allowed(event_kind):
        raise ConflictError(f"the {event_kind} allows {attempts_allowed(event_kind)} attempt(s)")


def _check_start(store: Store, values: Record) -> None:
    expected = 1 if is_false_start(int(values["reaction_ms"])) else 0
    require_computed(values, "false_start", expected)
    if not creating(values):
        return
    entry = store.get("ath_entries", int(values["entry_id"]))
    if str(entry["event_kind"]) not in TRACK_EVENTS:
        raise ValidationError("only track entries come under starter's orders")
    if entry["status"] != "entered":
        raise ConflictError(f"entry #{entry['id']} is {entry['status']}")


TRACK_SPEC = spec(
    "ath_tracks",
    code=text(max_length=20),
    name=text(max_length=80),
    lanes=count(minimum=4, maximum=10),
    surface=text(choices=SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
ATHLETE_SPEC = spec(
    "ath_athletes",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    category=text(choices=CATEGORIES),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
MEET_SPEC = spec(
    "ath_meets",
    code=text(max_length=20),
    name=text(max_length=80),
    track_id=ref(),
    starts_at=stamp(),
    status=status("scheduled", ("scheduled", "competing", "finished", "cancelled")),
    unique=("code",),
    transitions={
        "scheduled": ("competing", "cancelled"),
        "competing": ("finished", "cancelled"),
    },
)
ENTRY_SPEC = spec(
    "ath_entries",
    meet_id=ref(),
    athlete_id=ref(),
    event_kind=text(choices=EVENTS),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    best_mark=count(minimum=0, maximum=1_000_000, default=0),
    points=count(minimum=0, maximum=100_000, default=0),
    status=status("entered", ("entered", "finished", "disqualified", "withdrawn")),
    transitions={"entered": ("finished", "disqualified", "withdrawn")},
    validate=_check_entry,
)
RESULT_SPEC = spec(
    "ath_results",
    entry_id=ref(),
    attempt_number=count(minimum=1, maximum=6),
    recorded_at=stamp(),
    mark=count(minimum=1, maximum=1_000_000),
    wind_tenths=count(minimum=-100, maximum=100, default=0),
    wind_legal=flag(),
    points=count(minimum=0, maximum=100_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_result,
)
START_SPEC = spec(
    "ath_starts",
    entry_id=ref(),
    started_at=stamp(),
    reaction_ms=count(minimum=0, maximum=2_000),
    false_start=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_start,
)


def quote_athletics(event_kind: str, member_kind: str, mark: int, wind_tenths: int) -> Record:
    """Points, wind legality, attempts, and fee for a stated mark."""
    return {
        "event_kind": event_kind,
        "points": event_points(event_kind, mark),
        "wind_legal": 1 if wind_legal(event_kind, wind_tenths) else 0,
        "attempts_allowed": attempts_allowed(event_kind),
        "fee_cents": entry_fee_cents(member_kind),
    }


SPECS = specs_of(TRACK_SPEC, ATHLETE_SPEC, MEET_SPEC, ENTRY_SPEC, RESULT_SPEC, START_SPEC)


def qualifying_points(category: str) -> int:
    """Points line an athlete in this category must reach."""
    if category not in QUALIFYING_POINTS:
        raise ValidationError(f"category must be one of {', '.join(CATEGORIES)}")
    return QUALIFYING_POINTS[category]


def has_qualified(category: str, points: int) -> bool:
    """Whether an entry's points reach its category line."""
    if points < 0:
        raise ValidationError("points cannot be negative")
    return points >= qualifying_points(category)
