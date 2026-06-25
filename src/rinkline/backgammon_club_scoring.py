"""Scoring rules for backgammon_club: constants and pure helpers.

Split from ``backgammon_club_domain`` so the arithmetic reads apart
from the validators and specs that pin it onto rows; the
domain module re-exports every name here.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.units import notice_refund_cents, share_bp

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
    return share_bp(gammons, games, "gammons sit between zero and games")
