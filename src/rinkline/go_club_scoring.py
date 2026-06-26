"""Scoring rules for go_club: constants and pure helpers.

Split from ``go_club_domain`` so the arithmetic reads apart
from the validators and specs that pin it onto rows; the
domain module re-exports every name here.
"""

from __future__ import annotations

import re

from rinkline.errors import ValidationError
from rinkline.units import notice_refund_cents

BOARD_SIZES = (9, 13, 19)
BOARD_WOODS = ("kaya", "shin_kaya", "bamboo", "plastic")
MEMBER_KINDS = ("member", "guest", "junior")
# Even-game komi is 6.5 points; a handicap game keeps only the
# half point that breaks the tie, because the stones are the
# compensation. Both are stored doubled, in half-points.
EVEN_KOMI_HALF_POINTS = 13
HANDICAP_KOMI_HALF_POINTS = 1
MAX_HANDICAP_STONES = 9
# Columns run A-T with I skipped so a coordinate cannot be
# misread as the number one on a scoresheet.
COLUMNS = "ABCDEFGHJKLMNOPQRST"
GO_FEE_CENTS = {"member": 700, "guest": 1_100, "junior": 400}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
RESULT_KINDS = ("score", "resignation", "timeout", "forfeit")
_RANK = re.compile(r"([1-9][0-9]?)([kd])")


def rank_value(rank: str) -> int:
    """Numeric strength of a rank: 30k is -30, 1k is -1, 1d is 1.

    There is no zero rank: the step from 1 kyu to 1 dan is two
    values on this scale, which is exactly the two-stone swing
    the handicap table gives it.
    """
    match = _RANK.fullmatch(rank.strip().lower())
    if match is None:
        raise ValidationError(f"rank must look like 5k or 2d: {rank!r}")
    number = int(match.group(1))
    if match.group(2) == "k":
        if number > 30:
            raise ValidationError("kyu ranks run from 30k to 1k")
        return -number
    if number > 9:
        raise ValidationError("amateur dan ranks run from 1d to 9d")
    return number


def handicap_stones(black_rank: str, white_rank: str) -> int:
    """Stones black receives: the rank gap, capped at nine.

    A gap of one rank is an even game with komi, not a one-stone
    handicap, so a single step returns zero stones.
    """
    gap = rank_value(white_rank) - rank_value(black_rank)
    if gap <= 1:
        return 0
    return min(gap, MAX_HANDICAP_STONES)


def komi_half_points(stones: int) -> int:
    """Komi in half-points for a stated handicap."""
    if not 0 <= stones <= MAX_HANDICAP_STONES:
        raise ValidationError(f"handicap stones run 0-{MAX_HANDICAP_STONES}")
    return EVEN_KOMI_HALF_POINTS if stones == 0 else HANDICAP_KOMI_HALF_POINTS


def parse_coordinate(coordinate: str, board_size: int) -> tuple[int, int]:
    """(column, row) zero-based for a coordinate like Q16.

    The column letter must exist on the board (I never does) and
    the row counts from the bottom edge, 1 to the board size.
    """
    if board_size not in BOARD_SIZES:
        raise ValidationError(f"board_size must be one of {BOARD_SIZES}")
    text_value = coordinate.strip().upper()
    if len(text_value) < 2 or text_value[0] not in COLUMNS:
        raise ValidationError(f"coordinate column must be one of {COLUMNS[:board_size]}")
    column = COLUMNS.index(text_value[0])
    if column >= board_size:
        raise ValidationError(f"column {text_value[0]} is off a {board_size} board")
    try:
        row = int(text_value[1:])
    except ValueError:
        raise ValidationError(f"coordinate row must be a number: {coordinate!r}") from None
    if not 1 <= row <= board_size:
        raise ValidationError(f"row must sit between 1 and {board_size}")
    return column, row - 1


def coordinate_name(column: int, row: int, board_size: int) -> str:
    """The scoresheet spelling of a zero-based intersection."""
    if not 0 <= column < board_size or not 0 <= row < board_size:
        raise ValidationError("intersection sits off the board")
    return f"{COLUMNS[column]}{row + 1}"


def first_colour(stones: int) -> str:
    """Who moves first: white after handicap stones are placed."""
    return "white" if stones else "black"


def score_half_points(territory: int, prisoners: int, komi: int = 0) -> int:
    """One side's score doubled: territory, prisoners, and komi.

    ``komi`` arrives already in half-points; territory and
    prisoners are whole points, so they double. The result is
    exact integer arithmetic, never a rounded float.
    """
    if min(territory, prisoners, komi) < 0:
        raise ValidationError("territory, prisoners, and komi cannot be negative")
    return 2 * (territory + prisoners) + komi


def winner_by_score(black_half: int, white_half: int) -> tuple[str, int]:
    """(winner, margin in half-points); komi makes draws impossible."""
    if black_half == white_half:
        raise ValidationError("level scores cannot stand: komi breaks the tie")
    if black_half > white_half:
        return "black", black_half - white_half
    return "white", white_half - black_half


def thinking_seconds(main_minutes: int, byoyomi_periods: int, byoyomi_seconds: int) -> int:
    """Total clock a player may spend: main time plus byoyomi."""
    if main_minutes < 0 or byoyomi_periods < 0 or byoyomi_seconds < 0:
        raise ValidationError("clock values cannot be negative")
    if byoyomi_periods and not byoyomi_seconds:
        raise ValidationError("byoyomi periods need a period length")
    return main_minutes * 60 + byoyomi_periods * byoyomi_seconds


def match_fee_cents(member_kind: str) -> int:
    """Board fee for a match, by member kind."""
    if member_kind not in GO_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return GO_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Board fee returned when a pairing is called off, by notice."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


# Handicap stones sit on the star points in a fixed order:
# corners first, then sides, then the centre point.
_HOSHI_ORDER = (
    (3, 3),
    (15, 3),
    (15, 15),
    (3, 15),
    (9, 9),
    (3, 9),
    (15, 9),
    (9, 3),
    (9, 15),
)


def handicap_placement(stones: int, board_size: int) -> tuple[str, ...]:
    """Coordinates the handicap stones occupy, in placement order.

    Star points scale with the board: the 19x19 hoshi pattern
    is stated once and the smaller boards take their own
    corner and centre points, never a cropped copy.
    """
    if board_size not in BOARD_SIZES:
        raise ValidationError(f"board_size must be one of {BOARD_SIZES}")
    if not 0 <= stones <= MAX_HANDICAP_STONES:
        raise ValidationError(f"handicap stones run 0-{MAX_HANDICAP_STONES}")
    if board_size == 19:
        points = _HOSHI_ORDER
    elif board_size == 13:
        points = ((3, 3), (9, 3), (9, 9), (3, 9), (6, 6), (3, 6), (9, 6), (6, 3), (6, 9))
    else:
        points = ((2, 2), (6, 2), (6, 6), (2, 6), (4, 4), (2, 4), (6, 4), (4, 2), (4, 6))
    return tuple(coordinate_name(column, row, board_size) for column, row in points[:stones])


def result_text(kind: str, winner_colour: str, margin_half_points: int) -> str:
    """Scoresheet result: B+1.5, W+R, B+T, or W+F.

    The margin arrives in half-points and renders exactly: an
    even margin has no fraction, an odd one ends in .5.
    """
    if kind not in RESULT_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(RESULT_KINDS)}")
    if winner_colour not in ("black", "white"):
        raise ValidationError("winner_colour must be black or white")
    side = "B" if winner_colour == "black" else "W"
    if kind != "score":
        return f"{side}+{'R' if kind == 'resignation' else 'T' if kind == 'timeout' else 'F'}"
    if margin_half_points < 0:
        raise ValidationError("margin cannot be negative")
    whole, half = divmod(margin_half_points, 2)
    return f"{side}+{whole}.5" if half else f"{side}+{whole}"


def territory_share_bp(territory: int, board_size: int) -> int:
    """Share of the board held as territory, in basis points."""
    if board_size not in BOARD_SIZES:
        raise ValidationError(f"board_size must be one of {BOARD_SIZES}")
    if not 0 <= territory <= board_size * board_size:
        raise ValidationError("territory cannot pass the board's intersections")
    return territory * 10_000 // (board_size * board_size)


def prisoner_swing(black_prisoners: int, white_prisoners: int) -> int:
    """Net prisoner lead for black, in whole points.

    Each prisoner is a point of territory the other side must
    fill, so the swing is the plain difference; the half-point
    arithmetic in scoring doubles it from there.
    """
    if min(black_prisoners, white_prisoners) < 0:
        raise ValidationError("prisoners cannot be negative")
    return black_prisoners - white_prisoners


def rank_gap_text(black_rank: str, white_rank: str) -> str:
    """How the pairing reads on the ladder: even, or stones given.

    A one-rank gap is an even game with komi; wider gaps give
    handicap stones to black, capped at the nine star points.
    """
    stones = handicap_stones(black_rank, white_rank)
    if stones == 0:
        return "even game, komi to white"
    return f"{stones} handicap stones to black"


def score_margin_band(margin_half_points: int) -> str:
    """How close a counted result was, by margin in half-points."""
    if margin_half_points < 0:
        raise ValidationError("margin cannot be negative")
    if margin_half_points <= 1:
        return "half_point"
    if margin_half_points <= 10:
        return "close"
    if margin_half_points <= 40:
        return "clear"
    return "landslide"


def clock_share_bp(used_seconds: int, main_minutes: int) -> int:
    """Share of main time spent, in basis points, capped at full."""
    if used_seconds < 0 or main_minutes < 0:
        raise ValidationError("clock values cannot be negative")
    if main_minutes == 0:
        return 10_000 if used_seconds else 0
    return min(10_000, used_seconds * 10_000 // (main_minutes * 60))
