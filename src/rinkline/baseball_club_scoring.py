"""Scoring rules for baseball_club: constants and pure helpers.

Split from ``baseball_club_domain`` so the arithmetic reads apart
from the validators and specs that pin it onto rows; the
domain module re-exports every name here.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.units import notice_refund_cents, share_bp

DIAMOND_SURFACES = ("grass", "dirt", "turf")
MEMBER_KINDS = ("member", "guest", "junior")
AGE_BANDS = ("youth", "junior", "senior")
POSITIONS = (
    "pitcher",
    "catcher",
    "first_base",
    "second_base",
    "third_base",
    "shortstop",
    "left_field",
    "centre_field",
    "right_field",
)
# Scheduled length and the mercy line by age band: youth games
# are shorter and end sooner once the gap is beyond reach.
SCHEDULED_INNINGS = {"youth": 6, "junior": 7, "senior": 9}
MERCY_RUNS = {"youth": 10, "junior": 10, "senior": 10}
MERCY_AFTER_INNING = {"youth": 4, "junior": 5, "senior": 5}
# Daily pitch ceilings protect young arms; a pitcher who
# reaches the ceiling is done for the day, whatever the score.
PITCH_LIMITS = {"youth": 75, "junior": 95, "senior": 120}
OUTS_PER_HALF = 3
BASEBALL_FEE_CENTS = {"member": 1_000, "guest": 1_500, "junior": 500}
REFUND_TIERS = ((336, 9_000), (168, 5_000), (48, 2_500))


def scheduled_innings(age_band: str) -> int:
    """Innings a game in this age band is scheduled for."""
    if age_band not in SCHEDULED_INNINGS:
        raise ValidationError(f"age_band must be one of {', '.join(AGE_BANDS)}")
    return SCHEDULED_INNINGS[age_band]


def pitch_limit(age_band: str) -> int:
    """Daily pitch ceiling for the age band."""
    if age_band not in PITCH_LIMITS:
        raise ValidationError(f"age_band must be one of {', '.join(AGE_BANDS)}")
    return PITCH_LIMITS[age_band]


def pitches_left(age_band: str, thrown: int) -> int:
    """Pitches a pitcher may still throw today, floored at zero."""
    if thrown < 0:
        raise ValidationError("pitches thrown cannot be negative")
    return max(0, pitch_limit(age_band) - thrown)


def half_label(half_index: int) -> tuple[int, str]:
    """(inning, top/bottom) for a zero-based half-inning index."""
    if half_index < 0:
        raise ValidationError("half-inning index cannot be negative")
    return half_index // 2 + 1, "top" if half_index % 2 == 0 else "bottom"


def game_decided(
    age_band: str, inning: int, half: str, home_runs: int, away_runs: int
) -> str | None:
    """Why a game ends after this half, or ``None`` to play on.

    The bottom of the last scheduled inning is not played when
    the home side already leads; a home lead taken in that
    bottom half walks off at once; the mercy line ends a game
    once both sides have had their stated innings; a level
    game past the schedule plays on into extra innings.
    """
    scheduled = scheduled_innings(age_band)
    if min(inning, home_runs, away_runs) < 0 or half not in ("top", "bottom"):
        raise ValidationError("inning, runs, and half must be stated plainly")
    if inning >= scheduled and half == "top" and home_runs > away_runs:
        return "home_lead"
    if inning >= scheduled and half == "bottom" and home_runs != away_runs:
        return "walk_off" if home_runs > away_runs else "final"
    if (
        inning >= MERCY_AFTER_INNING[age_band]
        and half == "bottom"
        and abs(home_runs - away_runs) >= MERCY_RUNS[age_band]
    ):
        return "mercy"
    return None


def batting_average_thousandths(hits: int, at_bats: int) -> int:
    """Batting average times a thousand, exact integer division.

    Three hundred means .300; no at-bats yet reads as zero
    rather than dividing by nothing.
    """
    if hits < 0 or at_bats < 0 or hits > at_bats:
        raise ValidationError("hits sit between zero and at-bats")
    if at_bats == 0:
        return 0
    return hits * 1_000 // at_bats


def era_hundredths(earned_runs: int, outs_recorded: int) -> int:
    """Earned-run average times a hundred over nine innings.

    Twenty-seven outs make nine innings, so the rate is
    earned runs times twenty-seven over outs, scaled by a
    hundred and divided exactly.
    """
    if earned_runs < 0 or outs_recorded < 0:
        raise ValidationError("earned runs and outs cannot be negative")
    if outs_recorded == 0:
        return 0
    return earned_runs * 27 * 100 // outs_recorded


def count_after_pitch(balls: int, strikes: int, pitch: str) -> tuple[int, int, str]:
    """(balls, strikes, outcome) after one pitch of an at-bat.

    Four balls walk, three strikes strike out, and a foul with
    two strikes leaves the count where it stands — the batter
    stays alive on spoiled pitches.
    """
    if not 0 <= balls <= 3 or not 0 <= strikes <= 2:
        raise ValidationError("a live count sits within three balls and two strikes")
    if pitch == "ball":
        balls += 1
        return balls, strikes, "walk" if balls == 4 else "live"
    if pitch in ("strike", "foul"):
        if pitch == "foul" and strikes == 2:
            return balls, strikes, "live"
        strikes += 1
        return balls, strikes, "strikeout" if strikes == 3 else "live"
    raise ValidationError("pitch must be ball, strike, or foul")


def match_fee_cents(member_kind: str) -> int:
    """Diamond fee for a game, by member kind."""
    if member_kind not in BASEBALL_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return BASEBALL_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Diamond fee returned when a game is called off, by notice."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def total_bases(singles: int, doubles: int, triples: int, home_runs: int) -> int:
    """Total bases from a hit breakdown, weighted by kind."""
    if min(singles, doubles, triples, home_runs) < 0:
        raise ValidationError("hit counts cannot be negative")
    return singles + 2 * doubles + 3 * triples + 4 * home_runs


def slugging_thousandths(bases: int, at_bats: int) -> int:
    """Slugging percentage times a thousand, exact division.

    Five hundred means .500; no at-bats yet reads as zero
    rather than dividing by nothing.
    """
    if bases < 0 or at_bats < 0:
        raise ValidationError("bases and at-bats cannot be negative")
    if at_bats == 0:
        return 0
    return bases * 1_000 // at_bats


def win_percentage_thousandths(won: int, played: int) -> int:
    """Win percentage times a thousand, exact division."""
    if won < 0 or played < 0 or won > played:
        raise ValidationError("wins sit between zero and games played")
    if played == 0:
        return 0
    return won * 1_000 // played


def on_base_thousandths(
    hits: int, walks: int, hit_by_pitch: int, at_bats: int, sacrifice_flies: int
) -> int:
    """On-base percentage times a thousand, exact division.

    Walks and hit-by-pitch reach base without an at-bat, so
    they join both sides of the fraction; sacrifice flies join
    only the denominator.
    """
    if min(hits, walks, hit_by_pitch, at_bats, sacrifice_flies) < 0:
        raise ValidationError("batting counts cannot be negative")
    denominator = at_bats + walks + hit_by_pitch + sacrifice_flies
    if denominator == 0:
        return 0
    return (hits + walks + hit_by_pitch) * 1_000 // denominator


def ops_thousandths(on_base: int, slugging: int) -> int:
    """On-base plus slugging, both already in thousandths."""
    if min(on_base, slugging) < 0:
        raise ValidationError("rates cannot be negative")
    return on_base + slugging


def fielding_percentage_thousandths(putouts: int, assists: int, errors: int) -> int:
    """Fielding percentage times a thousand, exact division."""
    if min(putouts, assists, errors) < 0:
        raise ValidationError("fielding counts cannot be negative")
    chances = putouts + assists + errors
    if chances == 0:
        return 0
    return (putouts + assists) * 1_000 // chances


def run_differential(runs_for: int, runs_against: int) -> int:
    """Runs scored less runs conceded; negative is a losing side."""
    if min(runs_for, runs_against) < 0:
        raise ValidationError("run totals cannot be negative")
    return runs_for - runs_against


def strikeout_share_bp(strikeouts: int, outs_recorded: int) -> int:
    """Share of outs recorded by strikeout, in basis points."""
    return share_bp(strikeouts, outs_recorded, "strikeouts sit between zero and outs")
