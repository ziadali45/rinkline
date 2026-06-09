"""Domain layer for cricket_club.

Constants and rules: legal balls and extras, over notation, run
rates in exact hundredths, bowler over limits, league points,
fees, validators, and specs. A wide or no-ball adds a run
without consuming one of the six legal balls, so an over is a
count of legal deliveries and never of rows in the book. The
transactional half lives in ``cricket_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

BALLS_PER_OVER = 6
WICKETS_PER_INNINGS = 10
EXTRAS_KINDS = ("none", "wide", "no_ball", "bye", "leg_bye")
ILLEGAL_EXTRAS = ("wide", "no_ball")
PLAYER_ROLES = ("batter", "bowler", "all_rounder", "wicket_keeper")
SURFACES = ("grass", "artificial", "hybrid")
MEMBER_KINDS = ("member", "guest", "junior")
CRICKET_FEE_CENTS = {"member": 1_100, "guest": 1_700, "junior": 600}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
# League points: two for a win, one each for a tie, none for a
# loss, stated once so the table never invents a bonus point.
POINTS_WIN = 2
POINTS_TIE = 1


def is_legal_ball(extras_kind: str) -> bool:
    """Whether a delivery counts toward the six-ball over."""
    if extras_kind not in EXTRAS_KINDS:
        raise ValidationError(f"extras_kind must be one of {', '.join(EXTRAS_KINDS)}")
    return extras_kind not in ILLEGAL_EXTRAS


def delivery_runs(runs_off_bat: int, extras_kind: str, extra_runs: int) -> int:
    """Total runs from one delivery, extras penalty included.

    A wide or no-ball carries its one-run penalty inside
    ``extra_runs`` as recorded; byes and leg-byes are runs the
    batters ran. Runs off the bat on a wide are refused: the
    ball was, by definition, out of reach.
    """
    is_legal_ball(extras_kind)
    if not 0 <= runs_off_bat <= 6:
        raise ValidationError("runs_off_bat must sit between 0 and 6")
    if not 0 <= extra_runs <= 7:
        raise ValidationError("extra_runs must sit between 0 and 7")
    if extras_kind == "wide" and runs_off_bat:
        raise ValidationError("a wide cannot also score runs off the bat")
    if extras_kind in ILLEGAL_EXTRAS and extra_runs < 1:
        raise ValidationError(f"a {extras_kind} carries at least its one-run penalty")
    if extras_kind == "none" and extra_runs:
        raise ValidationError("extra runs need an extras kind")
    return runs_off_bat + extra_runs


def over_notation(legal_balls: int) -> str:
    """Cricket's overs.balls spelling: 26 legal balls is 4.2."""
    if legal_balls < 0:
        raise ValidationError("legal_balls cannot be negative")
    return f"{legal_balls // BALLS_PER_OVER}.{legal_balls % BALLS_PER_OVER}"


def run_rate_hundredths(runs: int, legal_balls: int) -> int:
    """Runs per over in exact hundredths, floored."""
    if runs < 0 or legal_balls < 1:
        raise ValidationError("a run rate needs runs and at least one legal ball")
    return runs * BALLS_PER_OVER * 100 // legal_balls


def required_rate_hundredths(runs_needed: int, balls_left: int) -> int:
    """Chase rate in hundredths, rounded up: the side must reach it."""
    if runs_needed < 1 or balls_left < 1:
        raise ValidationError("a chase needs runs still wanted and balls left")
    numerator = runs_needed * BALLS_PER_OVER * 100
    return -(-numerator // balls_left)


def bowler_over_limit(overs_limit: int) -> int:
    """Most overs one bowler may bowl: a fifth of the innings."""
    if not 5 <= overs_limit <= 50:
        raise ValidationError("overs_limit must sit between 5 and 50")
    return -(-overs_limit // 5)


def league_points(result: str) -> int:
    """Table points for a stated result."""
    match result:
        case "win":
            return POINTS_WIN
        case "tie":
            return POINTS_TIE
        case "loss":
            return 0
        case _:
            raise ValidationError("result must be win, tie, or loss")


def match_fee_cents(member_kind: str) -> int:
    """Match fee for the side, by member kind."""
    if member_kind not in CRICKET_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return CRICKET_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when rain or notice cancels a match."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    bowler_over_limit(int(values["overs_limit"]))
    if not creating(values):
        return
    pitch = store.get("cri_pitches", int(values["pitch_id"]))
    if pitch["status"] != "in_service":
        raise ConflictError(f"pitch {pitch['code']} is {pitch['status']}")
    team = store.get("cri_teams", int(values["team_id"]))
    if team["status"] != "active":
        raise ConflictError(f"team {team['code']} is {team['status']}")


def _check_ball(store: Store, values: Record) -> None:
    total = delivery_runs(
        int(values["runs_off_bat"]), str(values["extras_kind"]), int(values["extra_runs"])
    )
    require_computed(values, "total_runs", total)
    require_computed(values, "legal_ball", 1 if is_legal_ball(str(values["extras_kind"])) else 0)
    if not creating(values):
        return
    match = store.get("cri_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    for key in ("bowler_id", "batter_id"):
        player = store.get("cri_players", int(values[key]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")
    if int(values["bowler_id"]) == int(values["batter_id"]):
        raise ValidationError("a bowler cannot bowl at themselves")
    legal = store.sum_field(
        "cri_balls", "legal_ball", {"match_id": int(values["match_id"]), "status": "recorded"}
    )
    expected_over = legal // BALLS_PER_OVER + 1
    expected_ball = legal % BALLS_PER_OVER + 1
    if int(values["over_number"]) != expected_over or int(values["ball_in_over"]) != expected_ball:
        raise ValidationError(f"next delivery is over {expected_over} ball {expected_ball}")
    wickets = store.sum_field(
        "cri_balls", "wicket", {"match_id": int(values["match_id"]), "status": "recorded"}
    )
    if wickets + int(values["wicket"]) > WICKETS_PER_INNINGS:
        raise ValidationError("an innings has only ten wickets to lose")
    if expected_ball == 1 and legal:
        previous = store.latest(
            "cri_balls", where={"match_id": int(values["match_id"]), "status": "recorded"}
        )
        if previous is not None and int(previous["bowler_id"]) == int(values["bowler_id"]):
            raise ValidationError("a bowler cannot bowl consecutive overs")
    bowled = store.sum_field(
        "cri_balls",
        "legal_ball",
        {
            "match_id": int(values["match_id"]),
            "bowler_id": int(values["bowler_id"]),
            "status": "recorded",
        },
    )
    limit_balls = bowler_over_limit(int(match["overs_limit"])) * BALLS_PER_OVER
    if bowled + (1 if is_legal_ball(str(values["extras_kind"])) else 0) > limit_balls:
        raise ValidationError("that bowler has bowled their full allocation")


PITCH_SPEC = spec(
    "cri_pitches",
    code=text(max_length=20),
    name=text(max_length=72),
    surface=text(choices=SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
PLAYER_SPEC = spec(
    "cri_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    role=text(choices=PLAYER_ROLES),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"suspended": ("active", "retired"), "active": ("suspended", "retired")},
)
TEAM_SPEC = spec(
    "cri_teams",
    code=text(max_length=20),
    name=text(max_length=80),
    captain_name=text(max_length=80),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
MATCH_SPEC = spec(
    "cri_matches",
    pitch_id=ref(),
    team_id=ref(),
    opponent_name=text(max_length=80),
    starts_at=stamp(),
    overs_limit=count(minimum=5, maximum=50),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    runs=count(minimum=0, maximum=1_000, default=0),
    wickets=count(minimum=0, maximum=WICKETS_PER_INNINGS, default=0),
    legal_balls=count(minimum=0, maximum=300, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
BALL_SPEC = spec(
    "cri_balls",
    match_id=ref(),
    over_number=count(minimum=1, maximum=50),
    ball_in_over=count(minimum=1, maximum=BALLS_PER_OVER),
    bowler_id=ref(),
    batter_id=ref(),
    runs_off_bat=count(minimum=0, maximum=6),
    extras_kind=text(choices=EXTRAS_KINDS),
    extra_runs=count(minimum=0, maximum=7, default=0),
    wicket=flag(),
    total_runs=count(minimum=0, maximum=13, default=0),
    legal_ball=flag(),
    bowled_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_ball,
)
KIT_SPEC = spec(
    "cri_kit_bags",
    code=text(max_length=20),
    pads_pairs=count(minimum=0, maximum=20),
    helmets=count(minimum=0, maximum=20),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)


def quote_cricket(overs_limit: int, member_kind: str, target_runs: int) -> Record:
    """Bowler limit, fee, and the rate a full chase demands."""
    return {
        "bowler_over_limit": bowler_over_limit(overs_limit),
        "fee_cents": match_fee_cents(member_kind),
        "required_rate_hundredths": required_rate_hundredths(
            target_runs, overs_limit * BALLS_PER_OVER
        ),
        "points_for_a_win": league_points("win"),
    }


SPECS = specs_of(PITCH_SPEC, PLAYER_SPEC, TEAM_SPEC, MATCH_SPEC, BALL_SPEC, KIT_SPEC)
