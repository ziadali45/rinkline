"""Domain layer for badminton_club.

Constants and rules: rally scoring to twenty-one with the
two-point margin and thirty cap, shuttle speed ratings from
hall temperature, string tension bands by player grade,
court fees by peak band, ladder points, validators, and
specs. The transactional half lives in
``badminton_club_services``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

COURT_SURFACES = ("mat", "wood", "synthetic")
PLAYER_GRADES = ("social", "club", "county")
MATCH_FORMATS = ("singles", "doubles", "mixed")
# String tension band in pounds by grade; county strings run
# tighter and snap sooner, which the restring rule below uses.
TENSION_LBS = {"social": (18, 24), "club": (22, 28), "county": (26, 32)}
# Court rate per started half hour by peak band, exact cents.
HALF_HOUR_CENTS = {"off_peak": 500, "peak": 900}
PEAK_START_HOUR = 17
REFUND_TIERS = ((48, 9_000), (12, 5_000), (2, 2_500))
# Shuttle speed number by hall temperature in tenths: cold
# halls fly slow shuttles, warm halls need a slower number.
SPEED_BANDS = ((160, 76), (210, 77), (260, 78), (10_000, 79))
GAME_TARGET = 21
GAME_CAP = 30
GAMES_TO_WIN = 2
SHUTTLE_GRAMS = 5


def game_winner(home_points: int, away_points: int) -> str | None:
    """``home``, ``away``, or ``None`` while a game still runs.

    Rally scoring: first to twenty-one by two, except that
    twenty-nine all plays one last rally to thirty.
    """
    if home_points < 0 or away_points < 0:
        raise ValidationError("game points cannot be negative")
    if home_points > GAME_CAP or away_points > GAME_CAP:
        raise ValidationError("a game ends at thirty at the latest")
    high, low = max(home_points, away_points), min(home_points, away_points)
    if high == GAME_CAP and low >= GAME_CAP - 1:
        return "home" if home_points > away_points else "away"
    if high >= GAME_TARGET and high - low >= 2:
        return "home" if home_points > away_points else "away"
    return None


def game_score_legal(home_points: int, away_points: int) -> bool:
    """Whether a finished game score could actually have ended.

    A winner is necessary but not sufficient: 25-20 never
    happens because the game would have stopped at 22-20, so
    past the target the margin is exactly two, cap aside.
    """
    winner = game_winner(home_points, away_points)
    if winner is None:
        return False
    high, low = max(home_points, away_points), min(home_points, away_points)
    if high == GAME_CAP:
        return low in (GAME_CAP - 1, GAME_CAP - 2)
    if high == GAME_TARGET:
        return low <= GAME_TARGET - 2
    return high - low == 2 and low >= GAME_TARGET - 1


def shuttle_speed(temp_tenths_c: int) -> int:
    """Shuttle speed number for a hall temperature in tenths."""
    if temp_tenths_c < 0 or temp_tenths_c > 450:
        raise ValidationError("temp_tenths_c sits outside hall range")
    for ceiling, speed in SPEED_BANDS:
        if temp_tenths_c < ceiling:
            return speed
    raise AssertionError("speed bands cover every hall")  # pragma: no cover


def tension_ok(grade: str, tension_lbs: int) -> bool:
    """Whether a string tension sits in the player's grade band."""
    if grade not in TENSION_LBS:
        raise ValidationError(f"grade must be one of {', '.join(PLAYER_GRADES)}")
    low, high = TENSION_LBS[grade]
    return low <= tension_lbs <= high


def restring_due_hours(grade: str) -> int:
    """Playing hours before strings of one grade want replacing."""
    if grade not in TENSION_LBS:
        raise ValidationError(f"grade must be one of {', '.join(PLAYER_GRADES)}")
    return {"social": 60, "club": 40, "county": 25}[grade]


def peak_band(starts_at: str) -> str:
    """``peak`` from the evening hour on the stated date, else not."""
    return "peak" if parse_ts(starts_at, "starts_at").hour >= PEAK_START_HOUR else "off_peak"


def court_fee_cents(starts_at: str, minutes: int) -> int:
    """Exact court fee: started half hours at the band rate."""
    if minutes < 1:
        raise ValidationError("booking minutes must be positive")
    return HALF_HOUR_CENTS[peak_band(starts_at)] * (-(-minutes // 30))


def ladder_points(games_won: int, games_lost: int, point_diff: int) -> int:
    """Ladder points for a match: games first, rally margin capped."""
    if games_won < 0 or games_lost < 0:
        raise ValidationError("games cannot be negative")
    margin = max(-20, min(20, point_diff))
    return games_won * 10 - games_lost * 4 + margin


def shuttles_grams(shuttles_used: int) -> int:
    """Whole grams of feather shuttles a match consumed."""
    if shuttles_used < 0:
        raise ValidationError("shuttles_used cannot be negative")
    return shuttles_used * SHUTTLE_GRAMS


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled court, exact cents."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _booking_minutes(values: Record) -> int:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes < 30 or minutes > 240:
        raise ValidationError("a court booking runs thirty minutes to four hours")
    return minutes


def _check_court_booking(store: Store, values: Record) -> None:
    court = store.get("badminton_courts", int(values["court_id"]))
    fee = court_fee_cents(str(values["starts_at"]), _booking_minutes(values))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if court["status"] != "in_service":
        raise ConflictError(f"court {court['code']} is {court['status']}")
    clash = store.overlapping(
        "badminton_bookings",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"court_id": int(values["court_id"])},
    )
    if clash is not None:
        raise ConflictError(f"court {court['code']} already booked in #{clash['id']}")


def _check_match(store: Store, values: Record) -> None:
    if not creating(values):
        return
    if values["home_name"] == values["away_name"]:
        raise ValidationError("a side cannot play itself")
    booking = store.get("badminton_bookings", int(values["booking_id"]))
    if booking["status"] not in ("booked", "checked_in"):
        raise ConflictError(f"booking #{booking['id']} is {booking['status']}")
    played = store.count(
        "badminton_matches", {"booking_id": int(values["booking_id"]), "status": "playing"}
    )
    if played:
        raise ConflictError("that court already hosts a match")


def _check_game(store: Store, values: Record) -> None:
    home, away = int(values["home_points"]), int(values["away_points"])
    if not game_score_legal(home, away):
        raise ValidationError(f"{home}-{away} is not a finished game score")
    winner = game_winner(home, away)
    if values["winner"] != winner:
        raise ValidationError(f"winner must be the computed {winner}")
    if not creating(values):
        return
    match = store.get("badminton_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    number = int(values["game_number"])
    recorded = store.count(
        "badminton_games", {"match_id": int(values["match_id"]), "status": "recorded"}
    )
    if number != recorded + 1:
        raise ConflictError(f"game {number} recorded out of order")
    if number > 3:
        raise ValidationError("a match runs to three games at most")


def _check_racket(_store: Store, values: Record) -> None:
    if not tension_ok(str(values["grade"]), int(values["tension_lbs"])):
        raise ValidationError(
            f"tension {values['tension_lbs']} lbs sits outside the {values['grade']} band"
        )


COURT_SPEC = spec(
    "badminton_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=COURT_SURFACES),
    net_height_mm=count(minimum=1_400, maximum=1_700),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
BOOKING_SPEC = spec(
    "badminton_bookings",
    court_id=ref(),
    booked_by=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_court_booking,
)
MATCH_SPEC = spec(
    "badminton_matches",
    booking_id=ref(),
    match_format=text(choices=MATCH_FORMATS),
    home_name=text(max_length=80),
    away_name=text(max_length=80),
    shuttles_used=count(minimum=0, maximum=60, default=0),
    winner=text(max_length=10, required=False, default=""),
    status=status("playing", ("playing", "completed", "walkover")),
    transitions={"playing": ("completed", "walkover")},
    validate=_check_match,
)
GAME_SPEC = spec(
    "badminton_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=3),
    home_points=count(minimum=0, maximum=GAME_CAP),
    away_points=count(minimum=0, maximum=GAME_CAP),
    winner=text(choices=("home", "away")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_game,
)
RACKET_SPEC = spec(
    "badminton_rackets",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    grade=text(choices=PLAYER_GRADES),
    tension_lbs=count(minimum=10, maximum=40),
    strung_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_racket,
)


def grip_size(hand_length_mm: int) -> str:
    """Grip size label from hand length in millimetres."""
    if hand_length_mm < 120 or hand_length_mm > 260:
        raise ValidationError("hand length sits outside grip range")
    if hand_length_mm < 170:
        return "G6"
    if hand_length_mm < 190:
        return "G5"
    return "G4" if hand_length_mm < 210 else "G3"


def rally_seconds_estimate(total_points: int, match_format: str) -> int:
    """Rough court seconds a match ran, by format rally pace."""
    if match_format not in MATCH_FORMATS:
        raise ValidationError(f"match_format must be one of {', '.join(MATCH_FORMATS)}")
    if total_points < 1:
        raise ValidationError("total_points must be positive")
    pace = {"singles": 28, "doubles": 22, "mixed": 24}[match_format]
    return total_points * pace


def shuttle_tube_cents(shuttles: int, grade: str) -> int:
    """Exact cents for a tube share of feather shuttles."""
    if grade not in PLAYER_GRADES:
        raise ValidationError(f"grade must be one of {', '.join(PLAYER_GRADES)}")
    if shuttles < 1 or shuttles > 60:
        raise ValidationError("shuttles sit outside a tube order")
    per_shuttle = {"social": 90, "club": 140, "county": 210}[grade]
    return shuttles * per_shuttle


def quote_badminton(starts_at: str, minutes: int, temp_tenths_c: int) -> Record:
    """Exact court fee, peak band, and shuttle speed for a slot."""
    return {
        "peak_band": peak_band(starts_at),
        "fee_cents": court_fee_cents(starts_at, minutes),
        "shuttle_speed": shuttle_speed(temp_tenths_c),
    }


SPECS = specs_of(COURT_SPEC, BOOKING_SPEC, MATCH_SPEC, GAME_SPEC, RACKET_SPEC)
