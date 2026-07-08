"""Domain layer for handball_club: sanctions and timeouts.

Constants and rules: two thirty-minute halves, seven-metre
throws registered by outcome, warnings capped per team, the
two-minute suspension whose third serving disqualifies,
team timeouts capped per half and match, league points,
fees, validators, and specs. Goal totals are counted from
the recorded goals in SQL, never typed in. The transactional
half lives in ``handball_club_services`` and the table in
``handball_club_reports``.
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

COURT_SURFACES = ("wood", "synthetic", "resin")
MEMBER_KINDS = ("member", "guest", "junior")
POSITIONS = (
    "goalkeeper",
    "left_wing",
    "right_wing",
    "left_back",
    "right_back",
    "centre_back",
    "pivot",
)
GOAL_KINDS = ("open_play", "seven_metre", "fast_break", "empty_net")
THROW_OUTCOMES = ("goal", "saved", "missed")
SANCTION_KINDS = ("warning", "suspension", "disqualification")
# Three warnings a team, two minutes a suspension, and the
# third suspension is shown as a disqualification instead.
WARNING_LIMIT = 3
SUSPENSION_MINUTES = 2
SUSPENSION_LIMIT = 2
TIMEOUT_LIMIT = 3
TIMEOUT_HALF_LIMIT = 2
HALVES = 2
HALF_MINUTES = 30
MATCH_MINUTES = HALVES * HALF_MINUTES
WIN_POINTS = 2
DRAW_POINTS = 1
HANDBALL_FEE_CENTS = {"member": 800, "guest": 1_200, "junior": 400}
REFUND_TIERS = ((192, 9_000), (72, 5_000), (12, 2_500))


def half_of(minute: int) -> int:
    """Half a match minute falls in: one before thirty, else two."""
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"minute sits between 0 and {MATCH_MINUTES - 1}")
    return 1 if minute < HALF_MINUTES else 2


def sanction_return_minute(kind: str, minute: int) -> int:
    """Minute a sanctioned player may return to the court.

    A warning sends nobody off, a suspension runs two
    minutes capped at the buzzer, and a disqualification
    returns nobody before the end.
    """
    if kind not in SANCTION_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(SANCTION_KINDS)}")
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"sanction minute sits between 0 and {MATCH_MINUTES - 1}")
    if kind == "warning":
        return minute
    if kind == "suspension":
        return min(MATCH_MINUTES, minute + SUSPENSION_MINUTES)
    return MATCH_MINUTES


def league_points(goals_for: int, goals_against: int) -> int:
    """League points for one side: two, one, or nothing."""
    if min(goals_for, goals_against) < 0:
        raise ValidationError("goal counts cannot be negative")
    if goals_for > goals_against:
        return WIN_POINTS
    return DRAW_POINTS if goals_for == goals_against else 0


def match_fee_cents(member_kind: str) -> int:
    """Court fee for a match, by member kind."""
    if member_kind not in HANDBALL_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return HANDBALL_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Court fee returned when a fixture is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _match_team_ids(match: Record) -> tuple[int, int]:
    return int(match["home_team_id"]), int(match["away_team_id"])


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    check_fixture(store, values, "han_courts", "court_id", "han_teams")


def _check_goal(store: Store, values: Record) -> None:
    require_computed(values, "half", half_of(int(values["minute"])))
    if not creating(values):
        return
    match = require_playing(store, "han_matches", int(values["match_id"]))
    if int(values["team_id"]) not in _match_team_ids(match):
        raise ValidationError("only the two match teams can score in it")
    scorer = store.get("han_players", int(values["scorer_id"]))
    if int(scorer["team_id"]) != int(values["team_id"]):
        raise ValidationError("the scorer must belong to the scoring team")
    previous = store.latest(
        "han_goals", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    if previous is not None and int(values["minute"]) < int(previous["minute"]):
        raise ValidationError("goal minutes do not run backwards")


def _check_throw(store: Store, values: Record) -> None:
    require_computed(values, "half", half_of(int(values["minute"])))
    if not creating(values):
        return
    match = require_playing(store, "han_matches", int(values["match_id"]))
    if int(values["team_id"]) not in _match_team_ids(match):
        raise ValidationError("only the two match teams can take a seven-metre throw")
    shooter = store.get("han_players", int(values["shooter_id"]))
    if int(shooter["team_id"]) != int(values["team_id"]):
        raise ValidationError("the thrower must belong to the throwing team")


def _check_sanction(store: Store, values: Record) -> None:
    require_computed(
        values,
        "return_minute",
        sanction_return_minute(str(values["kind"]), int(values["minute"])),
    )
    if not creating(values):
        return
    match = require_playing(store, "han_matches", int(values["match_id"]))
    player = store.get("han_players", int(values["player_id"]))
    if int(player["team_id"]) not in _match_team_ids(match):
        raise ValidationError("only match players can be sanctioned in it")
    if (
        values["kind"] == "warning"
        and _team_sanctions(store, values, player, "warning") >= WARNING_LIMIT
    ):
        raise ValidationError("a team takes three warnings at most")
    if values["kind"] == "suspension":
        served = store.count(
            "han_sanctions",
            {
                "match_id": int(values["match_id"]),
                "player_id": int(values["player_id"]),
                "kind": "suspension",
                "status": "recorded",
            },
        )
        if served >= SUSPENSION_LIMIT:
            raise ValidationError("a third suspension is a disqualification")


def _team_sanctions(store: Store, values: Record, player: Record, kind: str) -> int:
    """Sanctions of one kind against a player's team, in SQL.

    The sanctions table names players, so the team count is
    summed over the squad register one bound count at a time.
    """
    total = 0
    for mate in store.list("han_players", where={"team_id": int(player["team_id"])}, order="code"):
        total += store.count(
            "han_sanctions",
            {
                "match_id": int(values["match_id"]),
                "player_id": int(mate["id"]),
                "kind": kind,
                "status": "recorded",
            },
        )
    return total


def _check_timeout(store: Store, values: Record) -> None:
    require_computed(values, "half", half_of(int(values["minute"])))
    if not creating(values):
        return
    match = require_playing(store, "han_matches", int(values["match_id"]))
    if int(values["team_id"]) not in _match_team_ids(match):
        raise ValidationError("only the two match teams can call a timeout")
    taken = store.count(
        "han_timeouts",
        {
            "match_id": int(values["match_id"]),
            "team_id": int(values["team_id"]),
            "status": "recorded",
        },
    )
    if taken >= TIMEOUT_LIMIT:
        raise ValidationError("a team takes three timeouts at most")
    this_half = store.count(
        "han_timeouts",
        {
            "match_id": int(values["match_id"]),
            "team_id": int(values["team_id"]),
            "half": int(values["half"]),
            "status": "recorded",
        },
    )
    if this_half >= TIMEOUT_HALF_LIMIT:
        raise ValidationError("a team takes two timeouts a half at most")


COURT_SPEC = spec(
    "han_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=COURT_SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
TEAM_SPEC = team_spec("han_teams")
PLAYER_SPEC = _player_spec("han_players", POSITIONS)
BALL_SPEC = spec(
    "han_balls",
    code=text(max_length=20),
    size=count(minimum=1, maximum=3),
    grip=text(choices=("resin", "no_resin")),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
MATCH_SPEC = _match_spec(
    "han_matches",
    "court_id",
    _check_match,
    (("home_goals", 100), ("away_goals", 100)),
    MEMBER_KINDS,
)
GOAL_SPEC = recorded_spec(
    "han_goals",
    match_id=ref(),
    team_id=ref(),
    scorer_id=ref(),
    kind=text(choices=GOAL_KINDS),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    half=count(minimum=1, maximum=HALVES, default=1),
    scored_at=stamp(),
    validate=_check_goal,
)
THROW_SPEC = spec(
    "han_throws",
    match_id=ref(),
    team_id=ref(),
    shooter_id=ref(),
    outcome=text(choices=THROW_OUTCOMES),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    half=count(minimum=1, maximum=HALVES, default=1),
    taken_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_throw,
)
SANCTION_SPEC = spec(
    "han_sanctions",
    match_id=ref(),
    player_id=ref(),
    kind=text(choices=SANCTION_KINDS),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    return_minute=count(minimum=0, maximum=MATCH_MINUTES, default=0),
    offence=text(max_length=80),
    sanctioned_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_sanction,
)
TIMEOUT_SPEC = spec(
    "han_timeouts",
    match_id=ref(),
    team_id=ref(),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    half=count(minimum=1, maximum=HALVES, default=1),
    called_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_timeout,
)


def quote_handball(home_goals: int, away_goals: int, member_kind: str) -> Record:
    """League points if the score stood, plus the court fee."""
    return {
        "home_league_points": league_points(home_goals, away_goals),
        "away_league_points": league_points(away_goals, home_goals),
        "timeouts_per_team": TIMEOUT_LIMIT,
        "suspension_minutes": SUSPENSION_MINUTES,
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(
    COURT_SPEC,
    TEAM_SPEC,
    PLAYER_SPEC,
    BALL_SPEC,
    MATCH_SPEC,
    GOAL_SPEC,
    THROW_SPEC,
    SANCTION_SPEC,
    TIMEOUT_SPEC,
)


def throw_conversion_bp(scored: int, taken: int) -> int:
    """Seven-metre throws converted, in basis points."""
    return share_bp(scored, taken, "throws scored sit between zero and taken")


def fast_break_share_bp(fast_break_goals: int, total_goals: int) -> int:
    """Share of goals scored on the fast break."""
    return share_bp(
        fast_break_goals, total_goals, "fast-break goals sit between zero and the total"
    )


def scoring_rate_bp(goals: int, matches: int) -> int:
    """Goals per match in basis points: 280000 is 28 a match."""
    return rate_bp(goals, matches, "goals and matches cannot be negative")


def sanction_rate_bp(sanctions: int, matches: int) -> int:
    """Sanctions per match in basis points."""
    return rate_bp(sanctions, matches, "sanctions and matches cannot be negative")


def second_half_share_bp(second_half_goals: int, total_goals: int) -> int:
    """Share of goals scored after the break."""
    return share_bp(
        second_half_goals, total_goals, "second-half goals sit between zero and the total"
    )


def timeout_use_bp(taken: int, matches: int) -> int:
    """Timeouts taken against the three a match allowed."""
    if taken < 0 or matches < 0 or taken > TIMEOUT_LIMIT * matches:
        raise ValidationError("timeouts taken sit inside the match allowance")
    if matches == 0:
        return 0
    return taken * 10_000 // (TIMEOUT_LIMIT * matches)
