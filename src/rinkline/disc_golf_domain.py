"""Domain layer for disc_golf.

Constants and rules: hole pars from distance bands, flight
numbers and stability, disc weight ceilings, round fees by
course size, score names, ratings, validators, and specs.
The transactional half lives in ``disc_golf_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

COURSE_SIZES = (9, 18, 27)
TEE_KINDS = ("concrete", "turf", "natural")
MEMBER_KINDS = ("member", "guest", "junior")
DISC_KINDS = ("putter", "midrange", "fairway", "distance")
# Speed band per disc kind; a putter thrown at driver speed
# is a mislabelled disc, not a fast putter.
SPEED_BANDS = {"putter": (1, 3), "midrange": (4, 6), "fairway": (6, 9), "distance": (9, 14)}
# Round fee by course size before the member share, in cents.
ROUND_FEE_CENTS = {9: 600, 18: 1_000, 27: 1_400}
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
REFUND_TIERS = ((24, 9_000), (4, 5_000), (1, 2_500))
MAX_DISC_GRAMS = 175
# Par by hole distance in metres, longest band last.
PAR_BANDS = ((75, 2), (140, 3), (220, 4), (10_000, 5))


def par_for_distance(distance_m: int) -> int:
    """Par one hole carries from its tee-to-basket distance."""
    if distance_m < 20:
        raise ValidationError("a hole runs at least twenty metres")
    for ceiling, par in PAR_BANDS:
        if distance_m <= ceiling:
            return par
    raise AssertionError("par bands cover every hole")  # pragma: no cover


def stability(turn: int, fade: int) -> str:
    """``understable``, ``stable``, or ``overstable`` flight."""
    if not -5 <= turn <= 1 or not 0 <= fade <= 5:
        raise ValidationError("turn and fade sit outside flight-number range")
    net = turn + fade
    if net <= -2:
        return "understable"
    return "stable" if net <= 1 else "overstable"


def speed_ok(disc_kind: str, speed: int) -> bool:
    """Whether a speed number sits in its disc kind's band."""
    if disc_kind not in SPEED_BANDS:
        raise ValidationError(f"disc_kind must be one of {', '.join(DISC_KINDS)}")
    low, high = SPEED_BANDS[disc_kind]
    return low <= speed <= high


def round_fee_cents(holes_count: int, member_kind: str) -> int:
    """Exact round fee: course size at the member kind's share."""
    if holes_count not in ROUND_FEE_CENTS:
        raise ValidationError("holes_count must be 9, 18, or 27")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return ROUND_FEE_CENTS[holes_count] * MEMBER_BP[member_kind] // 10_000


def score_name(throws: int, par: int) -> str:
    """Golf name for one hole score, ace before eagle."""
    if throws < 1 or par < 2:
        raise ValidationError("throws and par must be positive")
    if throws == 1:
        return "ace"
    names = {-3: "albatross", -2: "eagle", -1: "birdie", 0: "par", 1: "bogey"}
    relative = throws - par
    if relative in names:
        return names[relative]
    return f"{relative:+d}"


def round_rating(total_throws: int, course_par: int) -> int:
    """Club rating around a thousand, ten points per throw."""
    if total_throws < 1 or course_par < 1:
        raise ValidationError("throws and course par must be positive")
    return max(500, min(1_100, 1_000 + (course_par - total_throws) * 10))


def league_points(relative: int) -> int:
    """League points for a round relative to par, floored."""
    return max(0, 50 - relative * 5)


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for an abandoned round fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_hole(store: Store, values: Record) -> None:
    require_computed(values, "par", par_for_distance(int(values["distance_m"])))
    if not creating(values):
        return
    course = store.get("discgolf_courses", int(values["course_id"]))
    if int(values["hole_number"]) > int(course["holes_count"]):
        raise ValidationError(
            f"hole {values['hole_number']} sits outside a {course['holes_count']}-hole course"
        )
    duplicate = store.count(
        "discgolf_holes",
        {
            "course_id": int(values["course_id"]),
            "hole_number": int(values["hole_number"]),
            "status": "in_service",
        },
    )
    if duplicate:
        raise ConflictError(f"hole {values['hole_number']} already stands on that course")


def _check_round(store: Store, values: Record) -> None:
    course = store.get("discgolf_courses", int(values["course_id"]))
    fee = round_fee_cents(int(course["holes_count"]), str(values["member_kind"]))
    require_computed(values, "fee_cents", fee)
    if creating(values) and course["status"] != "open":
        raise ConflictError(f"course {course['code']} is {course['status']}")


def _check_score(store: Store, values: Record) -> None:
    hole = store.get("discgolf_holes", int(values["hole_id"]))
    require_computed(values, "relative", int(values["throws"]) - int(hole["par"]))
    if not creating(values):
        return
    round_row = store.get("discgolf_rounds", int(values["round_id"]))
    if round_row["status"] != "playing":
        raise ConflictError(f"round #{round_row['id']} is {round_row['status']}")
    if int(hole["course_id"]) != int(round_row["course_id"]):
        raise ValidationError("that hole stands on another course")
    duplicate = store.count(
        "discgolf_scores",
        {
            "round_id": int(values["round_id"]),
            "hole_id": int(values["hole_id"]),
            "status": "recorded",
        },
    )
    if duplicate:
        raise ConflictError("that hole is already scored in this round")


def _check_disc(_store: Store, values: Record) -> None:
    if not speed_ok(str(values["disc_kind"]), int(values["speed"])):
        raise ValidationError(
            f"speed {values['speed']} sits outside the {values['disc_kind']} band"
        )
    expected = stability(int(values["turn"]), int(values["fade"]))
    if values["stability"] != expected:
        raise ValidationError(f"stability must be the computed {expected}")
    if int(values["weight_grams"]) > MAX_DISC_GRAMS:
        raise ValidationError("a disc over the weight ceiling cannot be thrown")


COURSE_SPEC = spec(
    "discgolf_courses",
    code=text(max_length=20),
    name=text(max_length=80),
    holes_count=count(minimum=9, maximum=27),
    tee_kind=text(choices=TEE_KINDS),
    status=status("open", ("open", "resting", "closed")),
    unique=("code",),
    transitions={"open": ("resting", "closed"), "resting": ("open", "closed")},
)
HOLE_SPEC = spec(
    "discgolf_holes",
    course_id=ref(),
    hole_number=count(minimum=1, maximum=27),
    distance_m=count(minimum=20, maximum=400),
    par=count(minimum=2, maximum=5),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_hole,
)
ROUND_SPEC = spec(
    "discgolf_rounds",
    course_id=ref(),
    player_name=text(max_length=80),
    member_kind=text(choices=MEMBER_KINDS),
    started_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    total_throws=count(minimum=0, maximum=500, default=0),
    relative=count(minimum=-100, maximum=200, default=0),
    status=status("playing", ("playing", "completed", "abandoned")),
    transitions={"playing": ("completed", "abandoned")},
    validate=_check_round,
)
SCORE_SPEC = spec(
    "discgolf_scores",
    round_id=ref(),
    hole_id=ref(),
    throws=count(minimum=1, maximum=30),
    relative=count(minimum=-10, maximum=30),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_score,
)
DISC_SPEC = spec(
    "discgolf_discs",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    disc_kind=text(choices=DISC_KINDS),
    speed=count(minimum=1, maximum=14),
    glide=count(minimum=1, maximum=7),
    turn=count(minimum=-5, maximum=1),
    fade=count(minimum=0, maximum=5),
    stability=text(choices=("understable", "stable", "overstable")),
    weight_grams=count(minimum=100, maximum=300),
    status=status("in_bag", ("in_bag", "lost", "retired")),
    unique=("code",),
    transitions={"in_bag": ("lost", "retired"), "lost": ("in_bag", "retired")},
    validate=_check_disc,
)


def disc_for_distance(distance_m: int, wind_kmh: int) -> str:
    """Disc kind a stated throw wants, wind pushing heavier plastic."""
    if distance_m < 1 or wind_kmh < 0:
        raise ValidationError("distance and wind sit outside throwing range")
    reach = distance_m + wind_kmh * 2
    if reach < 40:
        return "putter"
    if reach < 80:
        return "midrange"
    return "fairway" if reach < 120 else "distance"


def putt_circle(distance_m: int) -> str:
    """``tap-in``, ``circle-one``, or ``circle-two`` putting zone."""
    if distance_m < 0:
        raise ValidationError("distance cannot be negative")
    if distance_m <= 3:
        return "tap-in"
    return "circle-one" if distance_m <= 10 else "circle-two"


def quote_disc_golf(holes_count: int, member_kind: str, distance_m: int) -> Record:
    """Exact round fee and the par a stated hole would carry."""
    return {
        "holes_count": holes_count,
        "fee_cents": round_fee_cents(holes_count, member_kind),
        "hole_par": par_for_distance(distance_m),
    }


SPECS = specs_of(COURSE_SPEC, HOLE_SPEC, ROUND_SPEC, SCORE_SPEC, DISC_SPEC)
