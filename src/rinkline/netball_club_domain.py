"""Domain layer for netball_club: centre passes and shooters.

Constants and rules: four fifteen-minute quarters, the two
shooting positions who alone may score, the centre pass that
alternates after every goal whichever side scored it, league
points with a close-defeat bonus, fees, validators, and specs.
Goal totals are counted from the recorded goals in SQL, never
typed in. The transactional half lives in
``netball_club_services`` and the table in
``netball_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, recorded_spec, ref, spec, stamp, status, text
from rinkline.store_spec import (
    SERVICE_TRANSITIONS,
    match_spec,
    player_spec,
    require_computed,
    require_playing,
    team_spec,
)
from rinkline.store_spec import check_fixture as _check_fixture
from rinkline.store_spec import creating as _creating
from rinkline.store_spec import specs_of as _specs_of
from rinkline.units import notice_refund_cents, rate_bp, share_bp

COURT_SURFACES = ("wood", "acrylic", "asphalt")
MEMBER_KINDS = ("member", "guest", "junior")
POSITIONS = (
    "goal_shooter",
    "goal_attack",
    "wing_attack",
    "centre",
    "wing_defence",
    "goal_defence",
    "goal_keeper",
)
# Only the two circle shooters may put the ball through the
# ring; a goal credited to anyone else is refused outright.
SHOOTING_POSITIONS = ("goal_shooter", "goal_attack")
INFRINGEMENT_KINDS = ("contact", "obstruction", "offside", "replayed_ball")
QUARTERS = 4
QUARTER_MINUTES = 15
MATCH_MINUTES = QUARTERS * QUARTER_MINUTES
# League points: three for a win, one for a draw, and one
# bonus for losing by five goals or fewer.
WIN_POINTS = 3
DRAW_POINTS = 1
LOSING_BONUS_MARGIN = 5
NETBALL_FEE_CENTS = {"member": 900, "guest": 1_400, "junior": 450}
REFUND_TIERS = ((240, 9_000), (120, 6_000), (24, 3_000))


def quarter_of(minute: int) -> int:
    """Quarter a match minute falls in, one to four.

    Minute sixty is the final whistle itself and still reads
    as the fourth quarter, so a goal on the whistle is legal.
    """
    if not 0 <= minute <= MATCH_MINUTES:
        raise ValidationError(f"minute sits between 0 and {MATCH_MINUTES}")
    return min(QUARTERS, minute // QUARTER_MINUTES + 1)


def league_points(goals_for: int, goals_against: int) -> tuple[int, int]:
    """(league points, losing bonus) for one side of a result."""
    if min(goals_for, goals_against) < 0:
        raise ValidationError("goal counts cannot be negative")
    if goals_for > goals_against:
        return WIN_POINTS, 0
    if goals_for == goals_against:
        return DRAW_POINTS, 0
    bonus = 1 if goals_against - goals_for <= LOSING_BONUS_MARGIN else 0
    return bonus, bonus


def expected_centre_pass(
    first_team_id: int, goals_recorded: int, home_team_id: int, away_team_id: int
) -> int:
    """Team whose centre pass precedes the next goal.

    The pass alternates after every goal regardless of who
    scored, so an even count of goals already recorded puts
    the pass back with the team that took the first one.
    """
    if first_team_id not in (home_team_id, away_team_id):
        raise ValidationError("the first centre pass belongs to a match team")
    if goals_recorded < 0:
        raise ValidationError("goals recorded cannot be negative")
    other = away_team_id if first_team_id == home_team_id else home_team_id
    return first_team_id if goals_recorded % 2 == 0 else other


def match_fee_cents(member_kind: str) -> int:
    """Court fee for a match, by member kind."""
    if member_kind not in NETBALL_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return NETBALL_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Court fee returned when a fixture is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    home_id = int(values["home_team_id"])
    away_id = int(values["away_team_id"])
    if home_id == away_id:
        raise ValidationError("a team cannot play themselves")
    if int(values["first_centre_pass_team_id"]) not in (home_id, away_id):
        raise ValidationError("the first centre pass belongs to a match team")
    _check_fixture(store, values, "net_courts", "court_id", "net_teams")


def _check_goal(store: Store, values: Record) -> None:
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not _creating(values):
        return
    match = require_playing(store, "net_matches", int(values["match_id"]))
    home_id = int(match["home_team_id"])
    away_id = int(match["away_team_id"])
    if int(values["team_id"]) not in (home_id, away_id):
        raise ValidationError("only the two match teams can score in it")
    shooter = store.get("net_players", int(values["shooter_id"]))
    if int(shooter["team_id"]) != int(values["team_id"]):
        raise ValidationError("the shooter must belong to the scoring team")
    if shooter["position"] not in SHOOTING_POSITIONS:
        raise ValidationError("only goal shooter and goal attack may score")
    recorded = store.count("net_goals", {"match_id": int(values["match_id"]), "status": "recorded"})
    expected = expected_centre_pass(
        int(match["first_centre_pass_team_id"]), recorded, home_id, away_id
    )
    if int(values["centre_pass_team_id"]) != expected:
        raise ValidationError("centre passes alternate after every goal")
    previous = store.latest(
        "net_goals", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    if previous is not None and int(values["minute"]) < int(previous["minute"]):
        raise ValidationError("goal minutes do not run backwards")


def _check_infringement(store: Store, values: Record) -> None:
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not _creating(values):
        return
    match = require_playing(store, "net_matches", int(values["match_id"]))
    player = store.get("net_players", int(values["player_id"]))
    if int(player["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only match players can infringe in it")


COURT_SPEC = spec(
    "net_courts",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=COURT_SURFACES),
    indoor=count(minimum=0, maximum=1, default=1),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
TEAM_SPEC = team_spec("net_teams")
PLAYER_SPEC = player_spec("net_players", POSITIONS)
BALL_SPEC = spec(
    "net_balls",
    code=text(max_length=20),
    size=count(minimum=4, maximum=5),
    grip=text(choices=("match", "training")),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
MATCH_SPEC = match_spec(
    "net_matches",
    "court_id",
    _check_match,
    (("home_goals", 200), ("away_goals", 200)),
    MEMBER_KINDS,
    extra={"first_centre_pass_team_id": ref()},
)
GOAL_SPEC = recorded_spec(
    "net_goals",
    match_id=ref(),
    team_id=ref(),
    shooter_id=ref(),
    centre_pass_team_id=ref(),
    minute=count(minimum=0, maximum=MATCH_MINUTES),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    scored_at=stamp(),
    validate=_check_goal,
)
INFRINGEMENT_SPEC = spec(
    "net_infringements",
    match_id=ref(),
    player_id=ref(),
    kind=text(choices=INFRINGEMENT_KINDS),
    minute=count(minimum=0, maximum=MATCH_MINUTES),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_infringement,
)


def quote_netball(home_goals: int, away_goals: int, member_kind: str) -> Record:
    """League points if the score stood, plus the court fee."""
    home_points, home_bonus = league_points(home_goals, away_goals)
    away_points, away_bonus = league_points(away_goals, home_goals)
    return {
        "home_league_points": home_points,
        "away_league_points": away_points,
        "home_losing_bonus": home_bonus,
        "away_losing_bonus": away_bonus,
        "quarters": QUARTERS,
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = _specs_of(
    COURT_SPEC, TEAM_SPEC, PLAYER_SPEC, BALL_SPEC, MATCH_SPEC, GOAL_SPEC, INFRINGEMENT_SPEC
)


def shooting_bp(made: int, attempted: int) -> int:
    """Shooting accuracy in basis points, exact division."""
    return share_bp(made, attempted, "goals made sit between zero and attempted")


def goal_share_bp(player_goals: int, team_goals: int) -> int:
    """One shooter's share of her team's goals, basis points."""
    return share_bp(player_goals, team_goals, "player goals sit between zero and the team total")


def goals_per_match_bp(goals: int, matches: int) -> int:
    """Goals per match in basis points: 420000 is 42 a match."""
    return rate_bp(goals, matches, "goals and matches cannot be negative")


def margin_band(goals_for: int, goals_against: int) -> str:
    """How a result sits against the close-defeat bonus line."""
    if min(goals_for, goals_against) < 0:
        raise ValidationError("goal counts cannot be negative")
    margin = goals_for - goals_against
    if margin > 0:
        return "win"
    if margin == 0:
        return "draw"
    if -margin <= LOSING_BONUS_MARGIN:
        return "losing_bonus"
    return "defeat"


def quarter_share_bp(quarter_goals: int, total_goals: int) -> int:
    """Share of a match's goals scored in one quarter."""
    return share_bp(quarter_goals, total_goals, "quarter goals sit between zero and the total")


def centre_pass_conversion_bp(goals_from_own_pass: int, centre_passes: int) -> int:
    """Goals scored off a side's own centre pass, basis points."""
    return share_bp(goals_from_own_pass, centre_passes, "centre pass counts cannot be negative")


def infringement_rate_bp(infringements: int, matches: int) -> int:
    """Infringements per match in basis points."""
    return rate_bp(infringements, matches, "infringements and matches cannot be negative")
