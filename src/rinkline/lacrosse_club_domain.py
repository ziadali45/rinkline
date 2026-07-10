"""Domain layer for lacrosse_club: two-pointers and faceoffs.

Constants and rules: four fifteen-minute quarters, the
two-point arc, assists credited beside the scorer, technical
and personal penalties timed in seconds, the five personal
fouls that foul a player out, league points, fees,
validators, and specs. Match points are summed from the
recorded goals in SQL, never typed in. The transactional
half lives in ``lacrosse_club_services`` and the table in
``lacrosse_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, recorded_spec, ref, spec, stamp, status, text
from rinkline.store_spec import (
    SERVICE_TRANSITIONS,
    check_fixture,
    creating,
    require_computed,
    require_playing,
    specs_of,
    team_spec,
)
from rinkline.store_spec import match_spec as _match_spec
from rinkline.store_spec import player_spec as _player_spec
from rinkline.units import notice_refund_cents, rate_bp, share_bp

FIELD_SURFACES = ("grass", "artificial_turf", "indoor_carpet")
MEMBER_KINDS = ("member", "guest", "junior")
POSITIONS = ("attack", "midfield", "defence", "goalkeeper", "faceoff_specialist")
HELMET_SIZES = ("small", "medium", "large")
# A shot from beyond the arc counts double; everything
# inside it counts the usual one.
GOAL_POINTS = {"one_point": 1, "two_point": 2}
PENALTY_KINDS = ("technical", "personal", "ejection")
TECHNICAL_SECONDS = 30
PERSONAL_FOUL_LIMIT = 5
QUARTERS = 4
QUARTER_MINUTES = 15
MATCH_MINUTES = QUARTERS * QUARTER_MINUTES
WIN_POINTS = 2
DRAW_POINTS = 1
LACROSSE_FEE_CENTS = {"member": 1_000, "guest": 1_500, "junior": 500}
REFUND_TIERS = ((240, 9_000), (96, 5_000), (24, 2_000))


def quarter_of(minute: int) -> int:
    """Quarter a match minute falls in, one to four."""
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"minute sits between 0 and {MATCH_MINUTES - 1}")
    return minute // QUARTER_MINUTES + 1


def goal_points(kind: str) -> int:
    """Points one goal carries, by where the shot was taken."""
    if kind not in GOAL_POINTS:
        raise ValidationError(f"kind must be one of {', '.join(GOAL_POINTS)}")
    return GOAL_POINTS[kind]


def penalty_seconds(kind: str, minutes: int, minute: int) -> int:
    """Seconds a penalised player sits out, by penalty kind.

    A technical foul is thirty seconds, a personal foul runs
    its stated one to three minutes, and an ejection runs to
    the final whistle from the minute it was called.
    """
    if kind not in PENALTY_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(PENALTY_KINDS)}")
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"penalty minute sits between 0 and {MATCH_MINUTES - 1}")
    if kind == "technical":
        if minutes != 0:
            raise ValidationError("a technical foul states no minutes")
        return TECHNICAL_SECONDS
    if kind == "personal":
        if not 1 <= minutes <= 3:
            raise ValidationError("a personal foul runs one to three minutes")
        return minutes * 60
    if minutes != 0:
        raise ValidationError("an ejection states no minutes")
    return (MATCH_MINUTES - minute) * 60


def league_points(points_for: int, points_against: int) -> int:
    """League points for one side: two, one, or nothing."""
    if min(points_for, points_against) < 0:
        raise ValidationError("point counts cannot be negative")
    if points_for > points_against:
        return WIN_POINTS
    return DRAW_POINTS if points_for == points_against else 0


def match_fee_cents(member_kind: str) -> int:
    """Field fee for a match, by member kind."""
    if member_kind not in LACROSSE_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return LACROSSE_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Field fee returned when a fixture is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    check_fixture(store, values, "lac_fields", "field_id", "lac_teams")


def _check_goal(store: Store, values: Record) -> None:
    require_computed(values, "points", goal_points(str(values["kind"])))
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not creating(values):
        return
    match = require_playing(store, "lac_matches", int(values["match_id"]))
    if int(values["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only the two match teams can score in it")
    scorer = store.get("lac_players", int(values["scorer_id"]))
    if int(scorer["team_id"]) != int(values["team_id"]):
        raise ValidationError("the scorer must belong to the scoring team")
    assist_id = values.get("assist_player_id")
    if assist_id is not None:
        if int(assist_id) == int(values["scorer_id"]):
            raise ValidationError("a scorer cannot assist their own goal")
        assister = store.get("lac_players", int(assist_id))
        if int(assister["team_id"]) != int(values["team_id"]):
            raise ValidationError("the assister must belong to the scoring team")
    previous = store.latest(
        "lac_goals", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    if previous is not None and int(values["minute"]) < int(previous["minute"]):
        raise ValidationError("goal minutes do not run backwards")


def _check_penalty(store: Store, values: Record) -> None:
    require_computed(
        values,
        "penalty_seconds",
        penalty_seconds(str(values["kind"]), int(values["minutes"]), int(values["minute"])),
    )
    if not creating(values):
        return
    match = require_playing(store, "lac_matches", int(values["match_id"]))
    player = store.get("lac_players", int(values["player_id"]))
    if int(player["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only match players can be penalised in it")
    if values["kind"] in ("personal", "ejection"):
        personal = store.count(
            "lac_penalties",
            {
                "match_id": int(values["match_id"]),
                "player_id": int(values["player_id"]),
                "kind": "personal",
                "status": "recorded",
            },
        )
        if personal >= PERSONAL_FOUL_LIMIT:
            raise ValidationError("five personal fouls foul a player out")


def _check_faceoff(store: Store, values: Record) -> None:
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not creating(values):
        return
    match = require_playing(store, "lac_matches", int(values["match_id"]))
    if int(values["winner_team_id"]) not in (
        int(match["home_team_id"]),
        int(match["away_team_id"]),
    ):
        raise ValidationError("only the two match teams can win a faceoff in it")
    winner = store.get("lac_players", int(values["winner_player_id"]))
    if int(winner["team_id"]) != int(values["winner_team_id"]):
        raise ValidationError("the faceoff winner must belong to the winning team")


FIELD_SPEC = spec(
    "lac_fields",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=FIELD_SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
TEAM_SPEC = team_spec("lac_teams")
PLAYER_SPEC = _player_spec("lac_players", POSITIONS, ("goals", "assists"))
HELMET_SPEC = spec(
    "lac_helmets",
    code=text(max_length=20),
    size=text(choices=HELMET_SIZES),
    shell=text(choices=("matte", "gloss")),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
MATCH_SPEC = _match_spec(
    "lac_matches",
    "field_id",
    _check_match,
    (("home_points", 200), ("away_points", 200), ("home_goals", 100), ("away_goals", 100)),
    MEMBER_KINDS,
)
GOAL_SPEC = recorded_spec(
    "lac_goals",
    match_id=ref(),
    team_id=ref(),
    scorer_id=ref(),
    assist_player_id=ref(required=False),
    kind=text(choices=tuple(GOAL_POINTS)),
    points=count(minimum=1, maximum=2, default=1),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    scored_at=stamp(),
    validate=_check_goal,
)
PENALTY_SPEC = spec(
    "lac_penalties",
    match_id=ref(),
    player_id=ref(),
    kind=text(choices=PENALTY_KINDS),
    minutes=count(minimum=0, maximum=3, default=0),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    penalty_seconds=count(minimum=0, maximum=MATCH_MINUTES * 60, default=0),
    offence=text(max_length=80),
    called_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_penalty,
)
FACEOFF_SPEC = spec(
    "lac_faceoffs",
    match_id=ref(),
    winner_team_id=ref(),
    winner_player_id=ref(),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    taken_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_faceoff,
)


def quote_lacrosse(one_point_goals: int, two_point_goals: int, member_kind: str) -> Record:
    """Points a hand of goals carries, plus the field fee."""
    if min(one_point_goals, two_point_goals) < 0:
        raise ValidationError("goal counts cannot be negative")
    return {
        "points": one_point_goals * GOAL_POINTS["one_point"]
        + two_point_goals * GOAL_POINTS["two_point"],
        "goals": one_point_goals + two_point_goals,
        "personal_foul_limit": PERSONAL_FOUL_LIMIT,
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(
    FIELD_SPEC,
    TEAM_SPEC,
    PLAYER_SPEC,
    HELMET_SPEC,
    MATCH_SPEC,
    GOAL_SPEC,
    PENALTY_SPEC,
    FACEOFF_SPEC,
)


def faceoff_bp(won: int, taken: int) -> int:
    """Faceoffs won in basis points, exact division."""
    return share_bp(won, taken, "faceoffs won sit between zero and taken")


def two_point_share_bp(two_point_points: int, total_points: int) -> int:
    """Share of scoring from beyond the arc, basis points."""
    return share_bp(
        two_point_points, total_points, "two-point points sit between zero and the total"
    )


def assist_rate_bp(assists: int, goals: int) -> int:
    """Assists per goal in basis points: 6000 is three in five."""
    return share_bp(assists, goals, "assists sit between zero and goals")


def points_per_match_bp(points: int, matches: int) -> int:
    """Points per match in basis points: 120000 is twelve a match."""
    return rate_bp(points, matches, "points and matches cannot be negative")


def scoreline_band(points_for: int, points_against: int) -> str:
    """How one-sided a result was, by the final margin."""
    if min(points_for, points_against) < 0:
        raise ValidationError("point counts cannot be negative")
    margin = points_for - points_against
    if margin >= 10:
        return "rout"
    if margin > 0:
        return "win"
    if margin == 0:
        return "draw"
    if margin <= -10:
        return "routed"
    return "defeat"


def penalty_rate_bp(penalties: int, matches: int) -> int:
    """Penalties per match in basis points."""
    return rate_bp(penalties, matches, "penalties and matches cannot be negative")
