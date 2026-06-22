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
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

PITCH_SURFACES = ("grass", "hybrid", "artificial")
MEMBER_KINDS = ("member", "guest", "junior")
POSITIONS = (
    "prop",
    "hooker",
    "lock",
    "flanker",
    "number_eight",
    "scrum_half",
    "fly_half",
    "centre",
    "wing",
    "full_back",
)
# A penalty try is worth seven outright and no conversion
# follows it; every other kind carries its face value.
SCORE_POINTS = {"try": 5, "conversion": 2, "penalty": 3, "drop_goal": 3, "penalty_try": 7}
TRY_KINDS = ("try", "penalty_try")
MATCH_MINUTES = 80
SIN_BIN_MINUTES = 10
# League points: four for a win, two for a draw, one bonus for
# four tries, one for losing by seven or fewer. Both bonuses
# can land in the same defeat.
WIN_POINTS = 4
DRAW_POINTS = 2
TRY_BONUS_TRIES = 4
LOSING_BONUS_MARGIN = 7
RUGBY_FEE_CENTS = {"member": 1_200, "guest": 1_800, "junior": 600}
REFUND_TIERS = ((336, 9_000), (168, 5_000), (48, 2_500))


def score_points(kind: str) -> int:
    """Points one scoring event carries, by kind."""
    if kind not in SCORE_POINTS:
        raise ValidationError(f"kind must be one of {', '.join(SCORE_POINTS)}")
    return SCORE_POINTS[kind]


def is_try(kind: str) -> bool:
    """Whether a scoring kind counts toward the try bonus."""
    score_points(kind)
    return kind in TRY_KINDS


def league_points(points_for: int, points_against: int, tries_for: int) -> tuple[int, int, int]:
    """(league points, try bonus, losing bonus) for one side."""
    if min(points_for, points_against, tries_for) < 0:
        raise ValidationError("scores and tries cannot be negative")
    base = WIN_POINTS if points_for > points_against else DRAW_POINTS
    if points_for < points_against:
        base = 0
    try_bonus = 1 if tries_for >= TRY_BONUS_TRIES else 0
    losing_bonus = 1 if 0 < points_against - points_for <= LOSING_BONUS_MARGIN else 0
    return base + try_bonus + losing_bonus, try_bonus, losing_bonus


def sin_bin_return_minute(card_minute: int) -> int:
    """Minute a sin-binned player may return: ten minutes on.

    A card late in the match returns after the final whistle
    on paper; the number is still the honest arithmetic, and
    the match simply ends first.
    """
    if not 0 <= card_minute <= MATCH_MINUTES:
        raise ValidationError(f"card minute sits between 0 and {MATCH_MINUTES}")
    return card_minute + SIN_BIN_MINUTES


def conversion_window_ok(try_minute: int, kick_minute: int) -> bool:
    """A conversion is taken promptly: same or next minute."""
    return try_minute <= kick_minute <= try_minute + 1


def match_fee_cents(member_kind: str) -> int:
    """Pitch fee for a match, by member kind."""
    if member_kind not in RUGBY_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return RUGBY_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Fixture fee returned when a pitch booking is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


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


def conversion_success_bp(made: int, attempted: int) -> int:
    """Conversion success in basis points, exact division.

    Ten thousand is every kick landed; no attempts yet reads
    as zero rather than dividing by nothing.
    """
    if made < 0 or attempted < 0 or made > attempted:
        raise ValidationError("conversions made sit between zero and attempted")
    if attempted == 0:
        return 0
    return made * 10_000 // attempted


def try_rate_bp(tries: int, matches: int) -> int:
    """Tries per match in basis points: 40000 is four a match."""
    if tries < 0 or matches < 0:
        raise ValidationError("tries and matches cannot be negative")
    if matches == 0:
        return 0
    return tries * 10_000 // matches


def margin_band(points_for: int, points_against: int) -> str:
    """How a result sits against the losing-bonus line."""
    if min(points_for, points_against) < 0:
        raise ValidationError("scores cannot be negative")
    margin = points_for - points_against
    if margin > 0:
        return "win"
    if margin == 0:
        return "draw"
    if -margin <= LOSING_BONUS_MARGIN:
        return "losing_bonus"
    return "defeat"


def scoring_share_bp(kind_points: int, total_points: int) -> int:
    """Share of scoring from one kind, in basis points."""
    if kind_points < 0 or total_points < 0 or kind_points > total_points:
        raise ValidationError("kind points sit between zero and the total")
    if total_points == 0:
        return 0
    return kind_points * 10_000 // total_points


def points_per_match_bp(points: int, matches: int) -> int:
    """Points per match in basis points: 240000 is 24 a match."""
    if points < 0 or matches < 0:
        raise ValidationError("points and matches cannot be negative")
    if matches == 0:
        return 0
    return points * 10_000 // matches


def kick_points(conversions: int, penalties: int, drop_goals: int) -> int:
    """Points from the boot: conversions, penalties, drop goals."""
    if min(conversions, penalties, drop_goals) < 0:
        raise ValidationError("kick counts cannot be negative")
    return (
        conversions * SCORE_POINTS["conversion"]
        + penalties * SCORE_POINTS["penalty"]
        + drop_goals * SCORE_POINTS["drop_goal"]
    )


def try_share_bp(tries: int, total_points: int) -> int:
    """Share of a side's points that came from tries themselves."""
    return scoring_share_bp(tries * SCORE_POINTS["try"], total_points)


def card_rate_bp(cards: int, matches: int) -> int:
    """Sin-bin cards per match in basis points: 5000 is one every two."""
    if cards < 0 or matches < 0:
        raise ValidationError("cards and matches cannot be negative")
    if matches == 0:
        return 0
    return cards * 10_000 // matches
