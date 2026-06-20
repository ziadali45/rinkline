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

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

BOARD_MATERIALS = ("leather", "cork", "wood", "vinyl")
MEMBER_KINDS = ("member", "guest", "junior")
# The cube only ever shows a power of two; 64 is the last face
# a club match may reach before the game is worth the match.
CUBE_VALUES = (1, 2, 4, 8, 16, 32, 64)
GAME_KINDS = ("single", "gammon", "backgammon")
# A gammon (loser bore nothing off) doubles the stake again; a
# backgammon (loser still has a checker on the bar or in the
# winner's home board) trebles it.
KIND_MULTIPLIER = {"single": 1, "gammon": 2, "backgammon": 3}
CHECKERS_PER_SIDE = 15
POINTS_ON_BOARD = 24
BACKGAMMON_FEE_CENTS = {"member": 600, "guest": 1_000, "junior": 350}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))


def cube_ok(value: int) -> bool:
    """Whether a cube value sits on the doubling ladder."""
    return value in CUBE_VALUES


def doubled_cube(value: int) -> int:
    """The cube face after one double; 64 cannot double again."""
    if not cube_ok(value):
        raise ValidationError(f"cube value must be one of {CUBE_VALUES}")
    if value == CUBE_VALUES[-1]:
        raise ValidationError("the cube is already at 64")
    return value * 2


def game_points(kind: str, cube_value: int) -> int:
    """Match points a game scores: cube times kind multiplier."""
    if kind not in KIND_MULTIPLIER:
        raise ValidationError(f"kind must be one of {', '.join(GAME_KINDS)}")
    if not cube_ok(cube_value):
        raise ValidationError(f"cube value must be one of {CUBE_VALUES}")
    return cube_value * KIND_MULTIPLIER[kind]


def kind_for(borne_off: int, on_bar: int, in_winner_home: int) -> str:
    """The game kind the loser's checkers leave behind.

    Bearing even one checker off holds the loss to a single;
    none off is a gammon, and a checker still on the bar or in
    the winner's home board makes it a backgammon.
    """
    if min(borne_off, on_bar, in_winner_home) < 0:
        raise ValidationError("checker counts cannot be negative")
    if borne_off > CHECKERS_PER_SIDE:
        raise ValidationError("a side has fifteen checkers")
    if borne_off:
        return "single"
    if on_bar or in_winner_home:
        return "backgammon"
    return "gammon"


def parse_position(spelling: str) -> dict[int, int]:
    """Point-to-checkers from a spelling like ``24:2,13:5,8:3,6:5``.

    Points run 1-24 from the player's own home board; bar and
    borne-off checkers are named ``bar`` and ``off`` and do not
    count toward the pip total. The whole side must account
    for exactly fifteen checkers, so a position cannot quietly
    lose one.
    """
    position: dict[int, int] = {}
    total = 0
    for part in spelling.split(","):
        piece = part.strip().lower()
        if not piece:
            continue
        label, sep, amount = piece.partition(":")
        if not sep:
            raise ValidationError(f"position entries look like 13:5: {part!r}")
        try:
            checkers = int(amount)
        except ValueError:
            raise ValidationError(f"checker count must be a number: {part!r}") from None
        if checkers < 1:
            raise ValidationError("a named point holds at least one checker")
        if label in ("bar", "off"):
            key = 25 if label == "bar" else 0
        else:
            try:
                key = int(label)
            except ValueError:
                raise ValidationError(f"point must be 1-24, bar, or off: {label!r}") from None
            if not 1 <= key <= POINTS_ON_BOARD:
                raise ValidationError(f"point must sit between 1 and {POINTS_ON_BOARD}")
        if key in position:
            raise ValidationError(f"point {label} is named twice")
        position[key] = checkers
        total += checkers
    if total != CHECKERS_PER_SIDE:
        raise ValidationError(f"a side has {CHECKERS_PER_SIDE} checkers, not {total}")
    return position


def pip_count(spelling: str) -> int:
    """Pips to bear off: checkers times distance, bar counts 25."""
    position = parse_position(spelling)
    return sum(point * checkers for point, checkers in position.items())


def opening_pip_count() -> int:
    """The pip count both sides start with: 167."""
    return pip_count("24:2,13:5,8:3,6:5")


def dice_moves(first: int, second: int) -> tuple[int, ...]:
    """Checker moves a roll grants: doubles play four times."""
    for die in (first, second):
        if not 1 <= die <= 6:
            raise ValidationError("dice show 1 to 6")
    if first == second:
        return (first, first, first, first)
    return (first, second)


def is_crawford(player_score: int, opponent_score: int, target_points: int) -> bool:
    """Whether the next game is the Crawford game.

    The first game after a player reaches one point short of
    the target is played with the cube dead, so the trailer
    cannot double their way back in one swing.
    """
    if target_points < 1:
        raise ValidationError("a match target is at least one point")
    return player_score == target_points - 1 or opponent_score == target_points - 1


def match_fee_cents(member_kind: str) -> int:
    """Board fee for a match, by member kind."""
    if member_kind not in BACKGAMMON_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return BACKGAMMON_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Match fee returned when a board booking is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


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


def made_points(spelling: str) -> tuple[int, ...]:
    """Points held with at least two checkers, highest first.

    A made point cannot be hit and blocks the opponent's
    runners; single checkers are blots and do not count.
    """
    position = parse_position(spelling)
    return tuple(
        point for point in sorted(position, reverse=True) if point and position[point] >= 2
    )


def prime_length(spelling: str) -> int:
    """Longest run of consecutive made points in a position.

    A six-point prime walls the opponent in completely; the
    count is the longest unbroken run, not the total made.
    """
    made = set(made_points(spelling))
    longest = 0
    run = 0
    for point in range(1, POINTS_ON_BOARD + 1):
        run = run + 1 if point in made else 0
        longest = max(longest, run)
    return longest


def race_lead(player_pips: int, opponent_pips: int) -> int:
    """Pip lead in a pure race: positive means ahead.

    Both counts come from ``pip_count`` over stated positions,
    so the lead is exact integer arithmetic, never an estimate
    typed beside the board.
    """
    if min(player_pips, opponent_pips) < 0:
        raise ValidationError("pip counts cannot be negative")
    return opponent_pips - player_pips


def blot_count(spelling: str) -> int:
    """Single checkers exposed to a hit in a position.

    A blot on the bar or borne off is not exposed; only a lone
    checker on a numbered point can be hit.
    """
    position = parse_position(spelling)
    return sum(1 for point, checkers in position.items() if 1 <= point <= 24 and checkers == 1)


def anchor_points(spelling: str) -> tuple[int, ...]:
    """Made points in the opponent's home board, highest first.

    An anchor on the 24 or 23 point is the defensive foothold
    a back game is built on; points 19-24 are that board.
    """
    return tuple(point for point in made_points(spelling) if point >= 19)


def bearoff_share_bp(borne_off: int) -> int:
    """Share of the fifteen checkers borne off, in basis points."""
    if not 0 <= borne_off <= CHECKERS_PER_SIDE:
        raise ValidationError(f"borne off runs 0-{CHECKERS_PER_SIDE}")
    return borne_off * 10_000 // CHECKERS_PER_SIDE


def cube_dead(target_points: int, player_points: int, opponent_points: int) -> bool:
    """Whether the cube is dead: Crawford, or match already decided."""
    if min(target_points, player_points, opponent_points) < 0:
        raise ValidationError("match points cannot be negative")
    if player_points >= target_points or opponent_points >= target_points:
        return True
    return is_crawford(player_points, opponent_points, target_points)


def gammon_share_bp(gammons: int, games: int) -> int:
    """Share of games won by gammon or backgammon, in basis points."""
    if gammons < 0 or games < 0 or gammons > games:
        raise ValidationError("gammons sit between zero and games")
    if games == 0:
        return 0
    return gammons * 10_000 // games
