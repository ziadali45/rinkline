"""Scoring arithmetic for the darts league: checkouts and fees.

Dart arithmetic, the checkout solver, fees, and board
geometry, split from validators and specs.
"""

from __future__ import annotations

from rinkline.errors import ValidationError

DIVISIONS = ("premier", "first", "second")
START_SCORES = (301, 501, 701)
# Match fee per player in cents by division; premier boards are
# the streamed pair, so their night costs the most to stage.
FEE_CENTS = {"premier": 900, "first": 600, "second": 400}
# Remaining scores no three-dart finish can take out, however
# the darts fall: the famous bogey numbers under 171.
BOGEY_REMAINING = (159, 162, 163, 165, 166, 168, 169)
MAX_CHECKOUT = 170
# Regulation geometry in millimetres: bull centre height and
# oche-to-board-face distance, checked at board inspection.
BULL_HEIGHT_MM = 1_730
OCHE_MM = 2_370


def dart_points(segment: int, multiplier: int) -> int:
    """Points one dart scores; the bull ring has no treble."""
    if segment == 0:
        if multiplier != 1:
            raise ValidationError("a missed board takes multiplier 1")
        return 0
    if segment == 25:
        if multiplier not in (1, 2):
            raise ValidationError("the bull scores 25 or 50, never a treble")
        return 25 * multiplier
    if not 1 <= segment <= 20:
        raise ValidationError(f"segment must sit 0-20 or 25: {segment}")
    if multiplier not in (1, 2, 3):
        raise ValidationError(f"multiplier must sit 1-3: {multiplier}")
    return segment * multiplier


def dart_label(segment: int, multiplier: int) -> str:
    """Scoreboard spelling of one dart: T20, D16, 5, Bull."""
    dart_points(segment, multiplier)
    if segment == 0:
        return "miss"
    if segment == 25:
        return "Bull" if multiplier == 2 else "25"
    return {1: "", 2: "D", 3: "T"}[multiplier] + str(segment)


def _dart_options() -> tuple[tuple[int, int, int], ...]:
    """Every scoring dart as (points, segment, multiplier), best first."""
    options = [(50, 25, 2), (25, 25, 1)]
    for segment in range(20, 0, -1):
        options.extend(
            [(segment * 3, segment, 3), (segment * 2, segment, 2), (segment, segment, 1)]
        )
    return tuple(sorted(options, reverse=True))


def checkout_possible(remaining: int) -> bool:
    """Whether a three-dart double-out finish exists at all."""
    return 2 <= remaining <= MAX_CHECKOUT and remaining not in BOGEY_REMAINING


def checkout_route(remaining: int) -> tuple[str, ...]:
    """A shortest double-out route for a remaining score.

    Searches one, then two, then three darts, preferring heavy
    scoring darts, and always ends on a double (the bull counts).
    Bogey numbers and scores over 170 refuse rather than guess.
    """
    if not checkout_possible(remaining):
        raise ValidationError(f"no three-dart checkout exists for {remaining}")
    doubles = [(points, segment, mult) for points, segment, mult in _dart_options() if mult == 2]
    for points, segment, mult in doubles:
        if points == remaining:
            return (dart_label(segment, mult),)
    for points, segment, mult in _dart_options():
        for finish, fsegment, fmult in doubles:
            if points + finish == remaining:
                return (dart_label(segment, mult), dart_label(fsegment, fmult))
    for first, fseg, fmult in _dart_options():
        for second, sseg, smult in _dart_options():
            for finish, dseg, dmult in doubles:
                if first + second + finish == remaining:
                    return (
                        dart_label(fseg, fmult),
                        dart_label(sseg, smult),
                        dart_label(dseg, dmult),
                    )
    raise ValidationError(f"no three-dart checkout exists for {remaining}")  # pragma: no cover


def visit_outcome(remaining: int, total: int, checkout_double: bool) -> tuple[int, bool, bool]:
    """Apply one visit: (remaining_after, bust, checkout).

    Scoring past the remaining, leaving exactly one, or taking
    the score to zero without a closing double all bust: the
    visit counts for nothing and the remaining stands.
    """
    if remaining < 2:
        raise ValidationError("a leg remaining must sit at 2 or more")
    if not 0 <= total <= 180:
        raise ValidationError(f"visit total must sit 0-180: {total}")
    left = remaining - total
    if left < 0 or left == 1 or (left == 0 and not checkout_double):
        return remaining, True, False
    return left, False, left == 0


def average_x100(points: int, visits: int) -> int:
    """Three-dart average in hundredths of a point, exact."""
    if points < 0 or visits < 1:
        raise ValidationError("points must not be negative and visits positive")
    return points * 100 // visits


def match_fee_cents(division: str, legs_to_win: int) -> int:
    """Both players' fees for a match of the stated length."""
    if division not in FEE_CENTS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}: {division!r}")
    if not 1 <= legs_to_win <= 11:
        raise ValidationError("legs_to_win must sit 1-11")
    return FEE_CENTS[division] * 2 + (legs_to_win - 1) * 100


def board_geometry_ok(bull_height_mm: int, oche_mm: int) -> bool:
    """Regulation height and oche within a centimetre either way."""
    return abs(bull_height_mm - BULL_HEIGHT_MM) <= 10 and abs(oche_mm - OCHE_MM) <= 10
