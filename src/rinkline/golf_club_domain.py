"""Domain layer for golf_club.

Constants and rules: course handicap from slope, the ninety-five
percent playing allowance, strokes received by stroke index,
Stableford points from the net score, fees, validators, and
specs. Handicaps are tenths throughout, so a 12.4 handicap is
124 and no float ever decides who gets a shot on the seventeenth.
The transactional half lives in ``golf_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

HOLE_COUNTS = (9, 18)
# Slope is rated against a neutral 113; the playing allowance
# then takes ninety-five percent for singles Stableford, both
# steps in exact integer tenths with half-up rounding stated.
NEUTRAL_SLOPE = 113
ALLOWANCE_PERCENT = 95
MEMBER_KINDS = ("member", "guest", "junior")
GREEN_FEE_CENTS = {"member": 2_500, "guest": 4_500, "junior": 1_200}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
TEE_COLOURS = ("white", "yellow", "red", "blue")


def _round_half_up(numerator: int, denominator: int) -> int:
    """Exact half-up division for possibly negative handicaps."""
    if numerator >= 0:
        return (numerator * 2 + denominator) // (denominator * 2)
    return -((-numerator * 2 + denominator) // (denominator * 2))


def course_handicap_tenths(handicap_tenths: int, slope: int) -> int:
    """Handicap index restated for a course of the given slope."""
    if not -50 <= handicap_tenths <= 540:
        raise ValidationError("handicap_tenths must sit between -50 and 540")
    if not 55 <= slope <= 155:
        raise ValidationError("slope must sit between 55 and 155")
    return _round_half_up(handicap_tenths * slope, NEUTRAL_SLOPE)


def playing_handicap(handicap_tenths: int, slope: int) -> int:
    """Whole shots received: course handicap at the allowance."""
    course = course_handicap_tenths(handicap_tenths, slope)
    return _round_half_up(course * ALLOWANCE_PERCENT, 1_000)


def strokes_received(shots: int, stroke_index: int, holes: int) -> int:
    """Shots on one hole: full rounds, then hardest holes first.

    Eighteen shots is one everywhere; nineteen is two on stroke
    index one and one elsewhere; a plus handicap gives shots
    back starting from the easiest hole, index eighteen.
    """
    if holes not in HOLE_COUNTS:
        raise ValidationError("a course has 9 or 18 holes")
    if not 1 <= stroke_index <= holes:
        raise ValidationError(f"stroke_index must sit between 1 and {holes}")
    if shots >= 0:
        return shots // holes + (1 if stroke_index <= shots % holes else 0)
    owed = -shots
    return -(owed // holes + (1 if stroke_index > holes - owed % holes else 0))


def stableford_points(par: int, strokes: int, received: int) -> int:
    """Points for a hole from its net score, floored at zero.

    Two points for a net par, one more per shot under it, one
    fewer per shot over; a picked-up ball is recorded as zero
    strokes and scores nothing rather than a pretend score.
    """
    if not 3 <= par <= 6:
        raise ValidationError("par must sit between 3 and 6")
    if strokes < 0 or strokes > 15:
        raise ValidationError("strokes must sit between 0 and 15")
    if strokes == 0:
        return 0
    return max(0, 2 + par - (strokes - received))


def gross_to_par(gross: int, course_par: int) -> int:
    """Signed difference from par, stated as a number not a word."""
    if gross < 0 or not 27 <= course_par <= 80:
        raise ValidationError("gross and course par must be plausible")
    return gross - course_par


def green_fee_cents(member_kind: str) -> int:
    """Exact green fee by member kind."""
    if member_kind not in GREEN_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return GREEN_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when a round is cancelled, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_round(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", green_fee_cents(str(values["member_kind"])))
    if not creating(values):
        return
    course = store.get("golf_courses", int(values["course_id"]))
    if course["status"] != "in_service":
        raise ConflictError(f"course {course['code']} is {course['status']}")
    player = store.get("golf_players", int(values["player_id"]))
    if player["status"] != "active":
        raise ConflictError(f"player {player['code']} is {player['status']}")
    shots = playing_handicap(int(player["handicap_tenths"]), int(course["slope"]))
    require_computed(values, "playing_handicap", shots)


def _check_hole(store: Store, values: Record) -> None:
    if not creating(values):
        return
    course = store.get("golf_courses", int(values["course_id"]))
    if int(values["hole_number"]) > int(course["holes"]):
        raise ValidationError(f"course {course['code']} has {course['holes']} holes")
    clash = store.count(
        "golf_holes",
        {"course_id": int(values["course_id"]), "hole_number": int(values["hole_number"])},
    )
    if clash:
        raise ConflictError(f"hole {values['hole_number']} is already carded for this course")
    index_clash = store.count(
        "golf_holes",
        {"course_id": int(values["course_id"]), "stroke_index": int(values["stroke_index"])},
    )
    if index_clash:
        raise ConflictError(f"stroke index {values['stroke_index']} is already taken")


def _check_score(store: Store, values: Record) -> None:
    hole = store.get("golf_holes", int(values["hole_id"]))
    round_row = store.get("golf_rounds", int(values["round_id"]))
    if int(hole["course_id"]) != int(round_row["course_id"]):
        raise ValidationError("that hole is not on the round's course")
    course = store.get("golf_courses", int(round_row["course_id"]))
    received = strokes_received(
        int(round_row["playing_handicap"]), int(hole["stroke_index"]), int(course["holes"])
    )
    require_computed(values, "strokes_received", received)
    points = stableford_points(int(hole["par"]), int(values["strokes"]), received)
    require_computed(values, "points", points)
    if int(values["putts"]) > int(values["strokes"]) and int(values["strokes"]):
        raise ValidationError("putts cannot exceed strokes on a holed-out hole")
    if not creating(values):
        return
    if round_row["status"] != "playing":
        raise ConflictError(f"round #{round_row['id']} is {round_row['status']}")
    taken = store.count("golf_scores", {"round_id": int(values["round_id"]), "status": "recorded"})
    if int(hole["hole_number"]) != taken + 1:
        raise ValidationError(f"next hole is number {taken + 1}")


COURSE_SPEC = spec(
    "golf_courses",
    code=text(max_length=20),
    name=text(max_length=80),
    holes=count(minimum=9, maximum=18),
    par=count(minimum=27, maximum=80),
    slope=count(minimum=55, maximum=155),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
PLAYER_SPEC = spec(
    "golf_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    handicap_tenths=count(minimum=-50, maximum=540),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
HOLE_SPEC = spec(
    "golf_holes",
    course_id=ref(),
    hole_number=count(minimum=1, maximum=18),
    par=count(minimum=3, maximum=6),
    stroke_index=count(minimum=1, maximum=18),
    length_metres=count(minimum=50, maximum=700),
    tee_colour=text(choices=TEE_COLOURS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    validate=_check_hole,
    transitions=SERVICE_TRANSITIONS,
)
ROUND_SPEC = spec(
    "golf_rounds",
    course_id=ref(),
    player_id=ref(),
    starts_at=stamp(),
    refund_cents=money(default=0),
    fee_cents=money(),
    member_kind=text(choices=MEMBER_KINDS),
    playing_handicap=count(minimum=-10, maximum=60, default=0),
    gross_strokes=count(minimum=0, maximum=270, default=0),
    stableford_points=count(minimum=0, maximum=120, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_round,
)
SCORE_SPEC = spec(
    "golf_scores",
    round_id=ref(),
    hole_id=ref(),
    strokes=count(minimum=0, maximum=15),
    putts=count(minimum=0, maximum=15, default=0),
    strokes_received=count(minimum=-3, maximum=4, default=0),
    points=count(minimum=0, maximum=8, default=0),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_score,
)
CART_SPEC = spec(
    "golf_carts",
    code=text(max_length=20),
    seats=count(minimum=1, maximum=6),
    battery_percent=count(minimum=0, maximum=100),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)


def quote_golf(handicap_tenths: int, slope: int, member_kind: str) -> Record:
    """Course and playing handicap with the green fee."""
    return {
        "course_handicap_tenths": course_handicap_tenths(handicap_tenths, slope),
        "playing_handicap": playing_handicap(handicap_tenths, slope),
        "fee_cents": green_fee_cents(member_kind),
        "allowance_percent": ALLOWANCE_PERCENT,
    }


SPECS = specs_of(COURSE_SPEC, PLAYER_SPEC, HOLE_SPEC, ROUND_SPEC, SCORE_SPEC, CART_SPEC)
