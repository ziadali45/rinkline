"""Domain layer for rugby_club: scores, bonus points, sin-bin.

Constants and rules: scoring values by kind (a penalty try is
seven with no conversion to follow), league points with try
and losing bonus points, the conversion that may only follow
its own try, sin-bin return minutes, fees, validators, and
specs. Match scores are summed from the recorded scoring
events in SQL, never typed as a total. The transactional half
lives in ``rugby_club_services`` and the table in
``rugby_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.rugby_club_scoring import DRAW_POINTS as DRAW_POINTS
from rinkline.rugby_club_scoring import LOSING_BONUS_MARGIN as LOSING_BONUS_MARGIN
from rinkline.rugby_club_scoring import MATCH_MINUTES as MATCH_MINUTES
from rinkline.rugby_club_scoring import MEMBER_KINDS as MEMBER_KINDS
from rinkline.rugby_club_scoring import PITCH_SURFACES as PITCH_SURFACES
from rinkline.rugby_club_scoring import POSITIONS as POSITIONS
from rinkline.rugby_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.rugby_club_scoring import RUGBY_FEE_CENTS as RUGBY_FEE_CENTS
from rinkline.rugby_club_scoring import SCORE_POINTS as SCORE_POINTS
from rinkline.rugby_club_scoring import SIN_BIN_MINUTES as SIN_BIN_MINUTES
from rinkline.rugby_club_scoring import TRY_BONUS_TRIES as TRY_BONUS_TRIES
from rinkline.rugby_club_scoring import TRY_KINDS as TRY_KINDS
from rinkline.rugby_club_scoring import WIN_POINTS as WIN_POINTS
from rinkline.rugby_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.rugby_club_scoring import card_rate_bp as card_rate_bp
from rinkline.rugby_club_scoring import conversion_success_bp as conversion_success_bp
from rinkline.rugby_club_scoring import conversion_window_ok as conversion_window_ok
from rinkline.rugby_club_scoring import is_try as is_try
from rinkline.rugby_club_scoring import kick_points as kick_points
from rinkline.rugby_club_scoring import league_points as league_points
from rinkline.rugby_club_scoring import margin_band as margin_band
from rinkline.rugby_club_scoring import match_fee_cents as match_fee_cents
from rinkline.rugby_club_scoring import points_per_match_bp as points_per_match_bp
from rinkline.rugby_club_scoring import score_points as score_points
from rinkline.rugby_club_scoring import scoring_share_bp as scoring_share_bp
from rinkline.rugby_club_scoring import sin_bin_return_minute as sin_bin_return_minute
from rinkline.rugby_club_scoring import try_rate_bp as try_rate_bp
from rinkline.rugby_club_scoring import try_share_bp as try_share_bp
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of


def _playing_match(store: Store, match_id: int) -> Record:
    """The fixture, refused unless play is under way."""
    match = store.get("rug_matches", match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    return match


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play themselves")
    if not creating(values):
        return
    pitch = store.get("rug_pitches", int(values["pitch_id"]))
    if pitch["status"] != "in_service":
        raise ConflictError(f"pitch {pitch['code']} is {pitch['status']}")
    for key in ("home_team_id", "away_team_id"):
        team = store.get("rug_teams", int(values[key]))
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")


def _check_score(store: Store, values: Record) -> None:
    require_computed(values, "points", score_points(str(values["kind"])))
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    if int(values["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only the two match teams can score in it")
    player = store.get("rug_players", int(values["player_id"]))
    if int(player["team_id"]) != int(values["team_id"]):
        raise ValidationError("the scorer must belong to the scoring team")
    previous = store.latest(
        "rug_scores", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    if previous is not None and int(values["minute"]) < int(previous["minute"]):
        raise ValidationError("scoring minutes do not run backwards")
    if values["kind"] == "conversion":
        # A conversion belongs to the try immediately before it,
        # by the same team, taken within a minute. A penalty try
        # already carries its seven, so nothing follows it.
        if previous is None or previous["kind"] != "try":
            raise ValidationError("a conversion follows a try, nothing else")
        if int(previous["team_id"]) != int(values["team_id"]):
            raise ValidationError("a conversion belongs to the try-scoring team")
        if not conversion_window_ok(int(previous["minute"]), int(values["minute"])):
            raise ValidationError("a conversion is taken within a minute of the try")


def _check_card(store: Store, values: Record) -> None:
    require_computed(values, "return_minute", sin_bin_return_minute(int(values["minute"])))
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    player = store.get("rug_players", int(values["player_id"]))
    if int(player["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only match players can be sin-binned in it")


TEAM_SPEC = spec(
    "rug_teams",
    code=text(max_length=20),
    name=text(max_length=80),
    captain_name=text(max_length=80),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
PLAYER_SPEC = spec(
    "rug_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    team_id=ref(),
    position=text(choices=POSITIONS),
    tries=count(minimum=0, maximum=100_000, default=0),
    status=status("active", ("active", "suspended", "retired")),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    unique=("code", "email"),
)
MATCH_SPEC = spec(
    "rug_matches",
    pitch_id=ref(),
    home_team_id=ref(),
    away_team_id=ref(),
    fee_cents=money(),
    refund_cents=money(default=0),
    member_kind=text(choices=MEMBER_KINDS),
    starts_at=stamp(),
    home_points=count(minimum=0, maximum=300, default=0),
    away_points=count(minimum=0, maximum=300, default=0),
    home_tries=count(minimum=0, maximum=50, default=0),
    away_tries=count(minimum=0, maximum=50, default=0),
    home_league_points=count(minimum=0, maximum=10, default=0),
    away_league_points=count(minimum=0, maximum=10, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
PITCH_SPEC = spec(
    "rug_pitches",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=PITCH_SURFACES),
    length_metres=count(minimum=90, maximum=110, default=100),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
BALL_SPEC = spec(
    "rug_balls",
    code=text(max_length=20),
    size=count(minimum=3, maximum=5),
    grip=text(choices=("standard", "wet_weather")),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
SCORE_SPEC = spec(
    "rug_scores",
    match_id=ref(),
    team_id=ref(),
    player_id=ref(),
    kind=text(choices=tuple(SCORE_POINTS)),
    points=count(minimum=2, maximum=7, default=2),
    minute=count(minimum=0, maximum=100),
    scored_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_score,
)
CARD_SPEC = spec(
    "rug_cards",
    match_id=ref(),
    player_id=ref(),
    minute=count(minimum=0, maximum=MATCH_MINUTES),
    return_minute=count(minimum=0, maximum=MATCH_MINUTES + SIN_BIN_MINUTES, default=0),
    offence=text(max_length=80),
    carded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_card,
)


def quote_rugby(home_tries: int, member_kind: str) -> Record:
    """Try-bonus line, sin-bin length, and fee for a fixture."""
    if home_tries < 0:
        raise ValidationError("tries cannot be negative")
    return {
        "try_bonus_at": TRY_BONUS_TRIES,
        "tries_to_bonus": max(0, TRY_BONUS_TRIES - home_tries),
        "sin_bin_minutes": SIN_BIN_MINUTES,
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(PITCH_SPEC, TEAM_SPEC, PLAYER_SPEC, BALL_SPEC, MATCH_SPEC, SCORE_SPEC, CARD_SPEC)
