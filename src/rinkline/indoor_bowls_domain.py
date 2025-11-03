"""Domain layer for indoor bowls: rinks, teams, matches, coaching.

Split from ``indoor_bowls_services`` so the declarative half
reads separately from the transactional service functions;
``indoor_bowls`` wires the CLI. Shots and ends are whole counts,
handicaps whole shots, bowl weights whole grams, fees integer
cents, and every match carries explicit operator dates.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

SURFACES = ("carpet", "synthetic", "wood")
DIVISIONS = ("premier", "first", "second", "social")
BIASES = ("narrow", "mid", "wide")
# Rink hire per hour in cents by division; premier league
# matches carry officials and the full hall, social roll-ups do not.
RINK_RATE_CENTS = {"premier": 2_400, "first": 1_800, "second": 1_200, "social": 800}
COACHING_RATE_CENTS = 3_000
RINK_STATUSES = ("available", "in_use", "under_repair", "retired")
TEAM_STATUSES = ("active", "suspended", "withdrawn")
PLAYER_STATUSES = ("active", "injured", "left")
MATCH_STATUSES = ("scheduled", "in_play", "completed", "cancelled", "abandoned")
SET_STATUSES = ("available", "on_loan", "under_repair", "retired")
COACHING_STATUSES = ("booked", "held", "cancelled", "no_show")
MAX_SHOTS_PER_END = 8
WIN_POINTS = 2
DRAW_POINTS = 1
ENDS_BONUS_POINTS = 1


def end_winner(home_shots: int, away_shots: int) -> str:
    """Who took an end: home, away, or a tied end nobody takes."""
    for name, shots in (("home_shots", home_shots), ("away_shots", away_shots)):
        if not 0 <= shots <= MAX_SHOTS_PER_END:
            raise ValidationError(f"{name} must sit 0-{MAX_SHOTS_PER_END}")
    if home_shots > away_shots:
        return "home"
    if away_shots > home_shots:
        return "away"
    return "tied"


def shot_difference(home_shots: int, away_shots: int) -> int:
    """Signed shot difference from the home side's point of view."""
    if home_shots < 0 or away_shots < 0:
        raise ValidationError("shots must not be negative")
    return home_shots - away_shots


def match_points(
    home_shots: int, away_shots: int, home_ends: int, away_ends: int
) -> tuple[int, int]:
    """League points: two for the win, one each drawn, ends bonus.

    The side taking more ends earns one bonus point on top of
    the result, so a narrow loss with more ends still leaves
    with something; a drawn match with split ends stays level.
    """
    if min(home_shots, away_shots, home_ends, away_ends) < 0:
        raise ValidationError("shots and ends must not be negative")
    if home_shots > away_shots:
        home, away = WIN_POINTS, 0
    elif away_shots > home_shots:
        home, away = 0, WIN_POINTS
    else:
        home, away = DRAW_POINTS, DRAW_POINTS
    if home_ends > away_ends:
        home += ENDS_BONUS_POINTS
    elif away_ends > home_ends:
        away += ENDS_BONUS_POINTS
    return home, away


def handicap_adjusted(shots: int, handicap: int) -> int:
    """Shots after a player's handicap is added to their card."""
    if shots < 0 or not 0 <= handicap <= 20:
        raise ValidationError("shots not negative and handicap sits 0-20")
    return shots + handicap


def rink_fee_cents(minutes: int, division: str) -> int:
    """Rink hire fee for a match length at the division rate."""
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    if division not in RINK_RATE_CENTS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}: {division!r}")
    return RINK_RATE_CENTS[division] * minutes // 60


def coaching_fee_cents(minutes: int, players: int) -> int:
    """Coaching fee split across the players sharing the session."""
    if minutes < 1 or players < 1:
        raise ValidationError("minutes and players must be positive")
    return COACHING_RATE_CENTS * minutes // 60 // players


def match_minutes(starts_at: str, ends_at: str) -> int:
    """Whole minutes a match runs, order refused if wrong."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "bowls match")
    return int((ends - starts).total_seconds()) // 60


def bowl_weight_ok(weight_grams: int, bias: str) -> bool:
    """Whether a bowl's weight sits in the club's legal band."""
    if bias not in BIASES:
        raise ValidationError(f"bias must be one of {', '.join(BIASES)}: {bias!r}")
    return 1_100 <= weight_grams <= 1_600


def ends_share_bp(ends_won: int, ends_played: int) -> int:
    """Share of ends a side took, exact basis points."""
    return basis_points(ends_won, ends_played, "ends played")


def _check_player(store: Store, values: Record) -> None:
    team = store.get("bowls_teams", int(values["team_id"]))
    if creating(values) and team["status"] != "active":
        raise ConflictError(f"team is {team['status']}")


def _check_match(store: Store, values: Record) -> None:
    minutes = match_minutes(str(values["starts_at"]), str(values["ends_at"]))
    rink = store.get("bowls_rinks", int(values["rink_id"]))
    home = store.get("bowls_teams", int(values["home_team_id"]))
    away = store.get("bowls_teams", int(values["away_team_id"]))
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play itself")
    expected = rink_fee_cents(minutes, str(home["division"]))
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    if rink["status"] in ("under_repair", "retired"):
        raise ConflictError(f"rink is {rink['status']}")
    for team in (home, away):
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")
    clash = store.overlapping(
        "bowls_matches",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"rink_id": rink["id"]},
    )
    if clash is not None:
        raise ConflictError(f"rink already hosts match #{clash['id']} then")
    for team in (home, away):
        for field in ("home_team_id", "away_team_id"):
            busy = store.overlapping(
                "bowls_matches",
                parse_ts(str(values["starts_at"])),
                parse_ts(str(values["ends_at"])),
                where={field: team["id"]},
            )
            if busy is not None:
                raise ConflictError(f"team {team['code']} already plays match #{busy['id']} then")


def _check_end(store: Store, values: Record) -> None:
    match = store.get("bowls_matches", int(values["match_id"]))
    winner = end_winner(int(values["home_shots"]), int(values["away_shots"]))
    if str(values["winner"]) != winner:
        raise ValidationError(f"winner for these shots is {winner}")
    if not creating(values):
        return
    if match["status"] not in ("scheduled", "in_play"):
        raise ConflictError(f"match is {match['status']}")
    played = store.count("bowls_ends", {"match_id": match["id"], "status": "recorded"})
    if played >= int(match["ends_planned"]):
        raise ConflictError(f"match already holds its {match['ends_planned']} ends")
    if int(values["end_number"]) != played + 1:
        raise ValidationError(f"next end number is {played + 1}")


def _check_set(_store: Store, values: Record) -> None:
    if not bowl_weight_ok(int(values["weight_grams"]), str(values["bias"])):
        raise ValidationError("bowl weight sits outside the legal band")


def _check_coaching(store: Store, values: Record) -> None:
    minutes = match_minutes(str(values["starts_at"]), str(values["ends_at"]))
    expected = coaching_fee_cents(minutes, int(values["players"]))
    require_computed(values, "fee_cents", expected)
    player = store.get("bowls_players", int(values["player_id"]))
    if creating(values) and player["status"] == "left":
        raise ConflictError("a player who left takes no coaching")


RINK_SPEC = spec(
    "bowls_rinks",
    code=text(max_length=20),
    name=text(max_length=60),
    surface=text(choices=SURFACES),
    length_m=count(minimum=20, maximum=60),
    status=status("available", RINK_STATUSES),
    unique=("code",),
    transitions={
        "available": ("in_use", "under_repair", "retired"),
        "in_use": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
)

TEAM_SPEC = spec(
    "bowls_teams",
    code=text(max_length=20),
    name=text(max_length=60),
    division=text(choices=DIVISIONS),
    captain_name=text(),
    captain_email=email("captain_email"),
    status=status("active", TEAM_STATUSES),
    unique=("code",),
    transitions={"active": ("suspended", "withdrawn"), "suspended": ("active", "withdrawn")},
)

PLAYER_SPEC = spec(
    "bowls_players",
    name=text(),
    email=email("email"),
    team_id=ref(),
    handicap=count(minimum=0, maximum=20),
    joined_at=stamp(),
    status=status("active", PLAYER_STATUSES),
    unique=("email",),
    transitions={"active": ("injured", "left"), "injured": ("active", "left")},
    validate=_check_player,
)

MATCH_SPEC = spec(
    "bowls_matches",
    rink_id=ref(),
    home_team_id=ref(),
    away_team_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    ends_planned=count(minimum=1, maximum=30),
    fee_cents=money(),
    status=status("scheduled", MATCH_STATUSES),
    transitions={
        "scheduled": ("in_play", "cancelled"),
        "in_play": ("completed", "abandoned"),
    },
    validate=_check_match,
)

END_SPEC = recorded_spec(
    "bowls_ends",
    match_id=ref(),
    end_number=count(minimum=1, maximum=30),
    home_shots=count(minimum=0, maximum=MAX_SHOTS_PER_END),
    away_shots=count(minimum=0, maximum=MAX_SHOTS_PER_END),
    winner=text(choices=("home", "away", "tied")),
    recorded_at=stamp(),
    validate=_check_end,
)

SET_SPEC = spec(
    "bowls_sets",
    code=text(max_length=20),
    owner_name=text(),
    weight_grams=count(minimum=1, maximum=5_000),
    bias=text(choices=BIASES),
    size=count(minimum=0, maximum=8),
    status=status("available", SET_STATUSES),
    unique=("code",),
    transitions={
        "available": ("on_loan", "under_repair", "retired"),
        "on_loan": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
    validate=_check_set,
)

COACHING_SPEC = spec(
    "bowls_coaching",
    player_id=ref(),
    coach_name=text(),
    starts_at=stamp(),
    ends_at=stamp(),
    players=count(minimum=1, maximum=20),
    fee_cents=money(),
    status=status("booked", COACHING_STATUSES),
    transitions={"booked": ("held", "cancelled", "no_show")},
    validate=_check_coaching,
)

SPECS = specs_of(RINK_SPEC, TEAM_SPEC, PLAYER_SPEC, MATCH_SPEC, END_SPEC, SET_SPEC, COACHING_SPEC)
