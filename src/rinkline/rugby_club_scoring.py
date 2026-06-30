"""Scoring rules for rugby_club: constants and pure helpers.

Split from ``rugby_club_domain`` so the arithmetic reads apart
from the validators and specs that pin it onto rows; the
domain module re-exports every name here.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.units import notice_refund_cents, rate_bp, share_bp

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


def conversion_success_bp(made: int, attempted: int) -> int:
    """Conversion success in basis points, exact division.

    Ten thousand is every kick landed; no attempts yet reads
    as zero rather than dividing by nothing.
    """
    return share_bp(made, attempted, "conversions made sit between zero and attempted")


def try_rate_bp(tries: int, matches: int) -> int:
    """Tries per match in basis points: 40000 is four a match."""
    return rate_bp(tries, matches, "tries and matches cannot be negative")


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
    return share_bp(kind_points, total_points, "kind points sit between zero and the total")


def points_per_match_bp(points: int, matches: int) -> int:
    """Points per match in basis points: 240000 is 24 a match."""
    return rate_bp(points, matches, "points and matches cannot be negative")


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
    return rate_bp(cards, matches, "cards and matches cannot be negative")
