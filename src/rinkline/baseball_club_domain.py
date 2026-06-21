"""Domain layer for baseball_club: innings, mercy, averages.

Constants and rules: scheduled innings by age band, the
half-inning sequence with its walk-off and mercy endings,
pitch-count ceilings by age, batting average in exact
thousandths, earned-run average in exact hundredths, fees,
validators, and specs. A game score is summed from its
recorded half-innings in SQL, never typed as a total. The
transactional half lives in ``baseball_club_services`` and
standings in ``baseball_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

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


def _check_game(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    scheduled_innings(str(values["age_band"]))
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play themselves")
    if not creating(values):
        return
    diamond = store.get("bb_diamonds", int(values["diamond_id"]))
    if diamond["status"] != "in_service":
        raise ConflictError(f"diamond {diamond['code']} is {diamond['status']}")
    for key in ("home_team_id", "away_team_id"):
        team = store.get("bb_teams", int(values[key]))
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")


def _check_half(store: Store, values: Record) -> None:
    if not creating(values):
        return
    game = store.get("bb_games", int(values["game_id"]))
    if game["status"] != "playing":
        raise ConflictError(f"game #{game['id']} is {game['status']}")
    played = store.count("bb_halves", {"game_id": int(values["game_id"]), "status": "recorded"})
    inning, half = half_label(played)
    if int(values["inning"]) != inning or values["half"] != half:
        raise ValidationError(f"next half is the {half} of inning {inning}")
    batting = int(game["away_team_id"]) if half == "top" else int(game["home_team_id"])
    if int(values["batting_team_id"]) != batting:
        raise ValidationError(
            f"the {half} half belongs to the {'away' if half == 'top' else 'home'} side"
        )
    if int(values["outs"]) != OUTS_PER_HALF:
        # Only a walk-off bottom half may end short of three outs.
        home_after = int(game["home_runs"]) + (int(values["runs"]) if half == "bottom" else 0)
        away_after = int(game["away_runs"]) + (int(values["runs"]) if half == "top" else 0)
        decided = game_decided(str(game["age_band"]), inning, half, home_after, away_after)
        if decided != "walk_off":
            raise ValidationError("a half-inning records three outs")


def _check_pitching(store: Store, values: Record) -> None:
    if int(values["pitches"]) > pitch_limit(str(values["age_band"])):
        raise ValidationError(
            f"pitch count passes the {values['age_band']} ceiling "
            f"of {pitch_limit(str(values['age_band']))}"
        )
    require_computed(
        values,
        "era_hundredths",
        era_hundredths(int(values["earned_runs"]), int(values["outs_recorded"])),
    )
    if not creating(values):
        return
    game = store.get("bb_games", int(values["game_id"]))
    if game["status"] not in ("playing", "finished"):
        raise ConflictError(f"game #{game['id']} is {game['status']}")
    player = store.get("bb_players", int(values["player_id"]))
    if int(player["team_id"]) not in (int(game["home_team_id"]), int(game["away_team_id"])):
        raise ValidationError("only game players can pitch in it")


GAME_SPEC = spec(
    "bb_games",
    diamond_id=ref(),
    home_team_id=ref(),
    away_team_id=ref(),
    refund_cents=money(default=0),
    member_kind=text(choices=MEMBER_KINDS),
    starts_at=stamp(),
    fee_cents=money(),
    age_band=text(choices=AGE_BANDS),
    home_runs=count(minimum=0, maximum=300, default=0),
    away_runs=count(minimum=0, maximum=300, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    # A finished game reopens only when its deciding half is
    # voided through the correction path in services.
    transitions={
        "scheduled": ("playing", "cancelled"),
        "playing": ("finished", "cancelled"),
        "finished": ("playing",),
    },
    validate=_check_game,
)
DIAMOND_SPEC = spec(
    "bb_diamonds",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=DIAMOND_SURFACES),
    fence_metres=count(minimum=90, maximum=140, default=120),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
TEAM_SPEC = spec(
    "bb_teams",
    code=text(max_length=20),
    name=text(max_length=80),
    captain_name=text(max_length=80),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
PLAYER_SPEC = spec(
    "bb_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    position=text(choices=POSITIONS),
    team_id=ref(),
    hits=count(minimum=0, maximum=100_000, default=0),
    at_bats=count(minimum=0, maximum=100_000, default=0),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
BAT_SPEC = spec(
    "bb_bats",
    code=text(max_length=20),
    length_inches=count(minimum=24, maximum=36),
    material=text(choices=("wood", "alloy", "composite")),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
HALF_SPEC = spec(
    "bb_halves",
    game_id=ref(),
    batting_team_id=ref(),
    inning=count(minimum=1, maximum=30),
    half=text(choices=("top", "bottom")),
    runs=count(minimum=0, maximum=50, default=0),
    hits=count(minimum=0, maximum=50, default=0),
    outs=count(minimum=0, maximum=OUTS_PER_HALF, default=OUTS_PER_HALF),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_half,
)
PITCHING_SPEC = spec(
    "bb_pitching",
    game_id=ref(),
    player_id=ref(),
    age_band=text(choices=AGE_BANDS),
    pitches=count(minimum=0, maximum=200),
    outs_recorded=count(minimum=0, maximum=100, default=0),
    earned_runs=count(minimum=0, maximum=50, default=0),
    era_hundredths=count(minimum=0, maximum=100_000, default=0),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_pitching,
)


def quote_baseball(age_band: str, member_kind: str) -> Record:
    """Scheduled innings, pitch ceiling, mercy line, and fee."""
    return {
        "scheduled_innings": scheduled_innings(age_band),
        "pitch_limit": pitch_limit(age_band),
        "mercy_runs": MERCY_RUNS[age_band],
        "mercy_after_inning": MERCY_AFTER_INNING[age_band],
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = specs_of(
    DIAMOND_SPEC, TEAM_SPEC, PLAYER_SPEC, BAT_SPEC, GAME_SPEC, HALF_SPEC, PITCHING_SPEC
)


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
    if strikeouts < 0 or outs_recorded < 0 or strikeouts > outs_recorded:
        raise ValidationError("strikeouts sit between zero and outs")
    if outs_recorded == 0:
        return 0
    return strikeouts * 10_000 // outs_recorded
