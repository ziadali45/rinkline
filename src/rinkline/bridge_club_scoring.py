"""Scoring arithmetic for the bridge club: contracts and IMPs.

Contract scoring, the vulnerability cycle, matchpoints,
and IMP conversion, split from validators and specs.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.units import basis_points

MOVEMENTS = ("mitchell", "howell", "barometer")
DIRECTIONS = ("north_south", "east_west")
STRAINS = ("clubs", "diamonds", "hearts", "spades", "no_trump")
DOUBLE_STATES = ("undoubled", "doubled", "redoubled")
DEALERS = ("north", "east", "south", "west")
# The sixteen-board vulnerability cycle, board 1 first: each row
# of four boards rotates the none/NS/EW/both order by one seat.
_VULNERABILITIES = ("none", "ns", "ew", "both")
VULNERABILITY_CYCLE = tuple(_VULNERABILITIES[(board // 4 + board % 4) % 4] for board in range(16))
# Session fee per pair in cents by movement; barometer nights
# need a scorer at every table, so they cost the most.
FEE_CENTS = {"mitchell": 500, "howell": 600, "barometer": 800}
# IMP thresholds: a score difference at or over the bound earns
# the index's IMPs, the standard international table.
_IMP_BOUNDS_LOW = (0, 20, 50, 90, 130, 170, 220, 270, 320, 370, 430, 500, 600, 750, 900)
_IMP_BOUNDS_HIGH = (1100, 1300, 1500, 1750, 2000, 2250, 2500, 3000, 3500, 4000)
IMP_BOUNDS = _IMP_BOUNDS_LOW + _IMP_BOUNDS_HIGH


def dealer_for_board(board_number: int) -> str:
    """Dealer rotates north, east, south, west by board number."""
    if board_number < 1:
        raise ValidationError("board_number must be positive")
    return DEALERS[(board_number - 1) % 4]


def vulnerability_for_board(board_number: int) -> str:
    """Vulnerability from the sixteen-board duplicate cycle."""
    if board_number < 1:
        raise ValidationError("board_number must be positive")
    return VULNERABILITY_CYCLE[(board_number - 1) % 16]


def _trick_value(level: int, strain: str) -> int:
    """Contract trick score before doubling, game line at 100."""
    if strain in ("clubs", "diamonds"):
        return level * 20
    if strain in ("hearts", "spades"):
        return level * 30
    return 40 + (level - 1) * 30


def _undertrick_penalty(under: int, double_state: str, vulnerable: bool) -> int:
    """Penalty points the declaring side pays for going down."""
    if double_state == "undoubled":
        return under * (100 if vulnerable else 50)
    steps = [200, 300] if vulnerable else [100, 200, 200]
    penalty = 0
    for index in range(under):
        penalty += steps[index] if index < len(steps) else 300
    return penalty * (2 if double_state == "redoubled" else 1)


def contract_score(
    level: int, strain: str, double_state: str, tricks_taken: int, vulnerable: bool
) -> int:
    """Duplicate score for the declaring side, signed.

    Trick score decides game (100+) or partscore; slams, the
    insult for making a doubled contract, and overtricks at
    their doubled rates all stack exactly as the Laws state.
    """
    if not 1 <= level <= 7:
        raise ValidationError(f"contract level must sit 1-7: {level}")
    if strain not in STRAINS:
        raise ValidationError(f"strain must be one of {', '.join(STRAINS)}: {strain!r}")
    if double_state not in DOUBLE_STATES:
        raise ValidationError(f"double_state must be one of {', '.join(DOUBLE_STATES)}")
    if not 0 <= tricks_taken <= 13:
        raise ValidationError(f"tricks_taken must sit 0-13: {tricks_taken}")
    target = 6 + level
    if tricks_taken < target:
        return -_undertrick_penalty(target - tricks_taken, double_state, vulnerable)
    multiplier = {"undoubled": 1, "doubled": 2, "redoubled": 4}[double_state]
    trick_score = _trick_value(level, strain) * multiplier
    score = trick_score
    score += (500 if vulnerable else 300) if trick_score >= 100 else 50
    if level == 6:
        score += 750 if vulnerable else 500
    if level == 7:
        score += 1_500 if vulnerable else 1_000
    score += {"undoubled": 0, "doubled": 50, "redoubled": 100}[double_state]
    over = tricks_taken - target
    if double_state == "undoubled":
        per_over = 20 if strain in ("clubs", "diamonds") else 30
    else:
        per_over = (200 if vulnerable else 100) * (2 if double_state == "redoubled" else 1)
    return score + over * per_over


def score_for_ns(
    level: int,
    strain: str,
    double_state: str,
    tricks_taken: int,
    declarer_side: str,
    vulnerability: str,
) -> int:
    """A result's score from north-south's side of the scoresheet."""
    if declarer_side not in ("ns", "ew"):
        raise ValidationError("declarer_side must be ns or ew")
    vulnerable = vulnerability in ("both", declarer_side)
    score = contract_score(level, strain, double_state, tricks_taken, vulnerable)
    return score if declarer_side == "ns" else -score


def imps_for_difference(difference: int) -> int:
    """International Match Points for a score difference, signed."""
    sign = -1 if difference < 0 else 1
    magnitude = abs(difference)
    imps = 0
    for bound in IMP_BOUNDS[1:]:
        if magnitude >= bound:
            imps += 1
    return sign * imps


def matchpoints_x2(scores: list[int], score: int) -> int:
    """Doubled matchpoints: two per pair beaten, one per tie.

    Doubled so a tie never forces a fraction onto the sheet;
    the top on a board played n times is 2(n-1).
    """
    return sum(2 if score > other else 1 if score == other else 0 for other in scores) - 1


def percentage_bp(matchpoints_x2_total: int, top_x2_total: int) -> int:
    """A pair's session percentage in basis points of the top."""
    if top_x2_total < 1:
        raise ValidationError("a percentage needs at least one scored board")
    return basis_points(matchpoints_x2_total, top_x2_total, "top matchpoints")


def session_fee_cents(movement: str, boards_planned: int) -> int:
    """Per-pair session fee; long sessions carry a board levy."""
    if movement not in FEE_CENTS:
        raise ValidationError(f"movement must be one of {', '.join(MOVEMENTS)}: {movement!r}")
    if not 1 <= boards_planned <= 36:
        raise ValidationError("boards_planned must sit 1-36")
    return FEE_CENTS[movement] + max(0, boards_planned - 24) * 10
