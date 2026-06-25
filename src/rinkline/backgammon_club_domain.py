"""Domain layer for backgammon_club: pips, cube, Crawford.

Constants and rules: the doubling cube ladder, gammon and
backgammon multipliers, pip counts parsed from a point-by-point
position spelling, dice moves, the Crawford game that freezes
the cube, fees, validators, and specs. Points are exact
integers: cube value times multiplier, never a typed total.
The transactional half lives in ``backgammon_club_services``
and positions in ``backgammon_club_reports``.
"""

from __future__ import annotations

from rinkline.backgammon_club_scoring import BACKGAMMON_FEE_CENTS as BACKGAMMON_FEE_CENTS
from rinkline.backgammon_club_scoring import BOARD_MATERIALS as BOARD_MATERIALS
from rinkline.backgammon_club_scoring import CHECKERS_PER_SIDE as CHECKERS_PER_SIDE
from rinkline.backgammon_club_scoring import CUBE_VALUES as CUBE_VALUES
from rinkline.backgammon_club_scoring import GAME_KINDS as GAME_KINDS
from rinkline.backgammon_club_scoring import KIND_MULTIPLIER as KIND_MULTIPLIER
from rinkline.backgammon_club_scoring import MEMBER_KINDS as MEMBER_KINDS
from rinkline.backgammon_club_scoring import POINTS_ON_BOARD as POINTS_ON_BOARD
from rinkline.backgammon_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.backgammon_club_scoring import anchor_points as anchor_points
from rinkline.backgammon_club_scoring import bearoff_share_bp as bearoff_share_bp
from rinkline.backgammon_club_scoring import blot_count as blot_count
from rinkline.backgammon_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.backgammon_club_scoring import cube_dead as cube_dead
from rinkline.backgammon_club_scoring import cube_ok as cube_ok
from rinkline.backgammon_club_scoring import dice_moves as dice_moves
from rinkline.backgammon_club_scoring import doubled_cube as doubled_cube
from rinkline.backgammon_club_scoring import game_points as game_points
from rinkline.backgammon_club_scoring import gammon_share_bp as gammon_share_bp
from rinkline.backgammon_club_scoring import is_crawford as is_crawford
from rinkline.backgammon_club_scoring import kind_for as kind_for
from rinkline.backgammon_club_scoring import made_points as made_points
from rinkline.backgammon_club_scoring import match_fee_cents as match_fee_cents
from rinkline.backgammon_club_scoring import opening_pip_count as opening_pip_count
from rinkline.backgammon_club_scoring import parse_position as parse_position
from rinkline.backgammon_club_scoring import pip_count as pip_count
from rinkline.backgammon_club_scoring import prime_length as prime_length
from rinkline.backgammon_club_scoring import race_lead as race_lead
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of


def _playing_match(store: Store, match_id: int) -> Record:
    """The match, refused unless the cube is in play."""
    match = store.get("bg_matches", match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    return match


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    if int(values["player_id"]) == int(values["opponent_id"]):
        raise ValidationError("a player cannot play themselves")
    if not creating(values):
        return
    board = store.get("bg_boards", int(values["board_id"]))
    if board["status"] != "in_service":
        raise ConflictError(f"board {board['code']} is {board['status']}")
    for key in ("player_id", "opponent_id"):
        player = store.get("bg_players", int(values[key]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")


def _check_game(store: Store, values: Record) -> None:
    kind = kind_for(
        int(values["loser_borne_off"]), int(values["loser_on_bar"]), int(values["loser_in_home"])
    )
    if values["kind"] != kind:
        raise ValidationError("kind is computed from the loser's checkers")
    require_computed(values, "points", game_points(kind, int(values["cube_value"])))
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    if int(values["winner_id"]) not in (int(match["player_id"]), int(match["opponent_id"])):
        raise ValidationError("only the two match players can win a game in it")
    crawford = is_crawford(
        int(match["player_points"]), int(match["opponent_points"]), int(match["target_points"])
    ) and not int(match["crawford_played"])
    require_computed(values, "crawford", 1 if crawford else 0)
    if crawford and int(values["cube_value"]) != 1:
        raise ValidationError("the Crawford game is played with the cube dead at 1")
    played = store.count("bg_games", {"match_id": int(values["match_id"]), "status": "recorded"})
    if int(values["game_number"]) != played + 1:
        raise ValidationError(f"next game is number {played + 1}")


def _check_roll(store: Store, values: Record) -> None:
    moves = dice_moves(int(values["first_die"]), int(values["second_die"]))
    require_computed(values, "moves", len(moves))
    require_computed(values, "pip_count", pip_count(str(values["position"])))
    if not creating(values):
        return
    match = _playing_match(store, int(values["match_id"]))
    if int(values["player_id"]) not in (int(match["player_id"]), int(match["opponent_id"])):
        raise ValidationError("only the two match players can roll in it")


PLAYER_SPEC = spec(
    "bg_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    rating=count(minimum=0, maximum=3_000, default=1_500),
    matches_won=count(minimum=0, maximum=100_000, default=0),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
MATCH_SPEC = spec(
    "bg_matches",
    board_id=ref(),
    player_id=ref(),
    opponent_id=ref(),
    starts_at=stamp(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    target_points=count(minimum=1, maximum=25),
    player_points=count(minimum=0, maximum=100, default=0),
    opponent_points=count(minimum=0, maximum=100, default=0),
    crawford_played=count(minimum=0, maximum=1, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
BOARD_SPEC = spec(
    "bg_boards",
    code=text(max_length=20),
    name=text(max_length=80),
    material=text(choices=BOARD_MATERIALS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
DICE_SPEC = spec(
    "bg_dice_sets",
    code=text(max_length=20),
    precision=count(minimum=0, maximum=1, default=1),
    diameter_tenths_mm=count(minimum=100, maximum=200),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
GAME_SPEC = spec(
    "bg_games",
    match_id=ref(),
    game_number=count(minimum=1, maximum=100),
    winner_id=ref(),
    kind=text(choices=GAME_KINDS),
    cube_value=count(minimum=1, maximum=64, default=1),
    points=count(minimum=1, maximum=192, default=1),
    loser_borne_off=count(minimum=0, maximum=15, default=0),
    loser_on_bar=count(minimum=0, maximum=15, default=0),
    loser_in_home=count(minimum=0, maximum=15, default=0),
    crawford=count(minimum=0, maximum=1, default=0),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_game,
)
ROLL_SPEC = spec(
    "bg_rolls",
    match_id=ref(),
    player_id=ref(),
    first_die=count(minimum=1, maximum=6),
    second_die=count(minimum=1, maximum=6),
    moves=count(minimum=2, maximum=4, default=2),
    position=text(max_length=120),
    pip_count=count(minimum=0, maximum=375, default=0),
    rolled_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_roll,
)


def quote_backgammon(target_points: int, member_kind: str) -> Record:
    """Opening pips, Crawford line, and fee for a match length."""
    if not 1 <= target_points <= 25:
        raise ValidationError("target_points runs 1-25")
    return {
        "target_points": target_points,
        "crawford_at": target_points - 1,
        "opening_pip_count": opening_pip_count(),
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(BOARD_SPEC, PLAYER_SPEC, DICE_SPEC, MATCH_SPEC, GAME_SPEC, ROLL_SPEC)
