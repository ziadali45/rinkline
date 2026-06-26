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

from rinkline.baseball_club_scoring import AGE_BANDS as AGE_BANDS
from rinkline.baseball_club_scoring import BASEBALL_FEE_CENTS as BASEBALL_FEE_CENTS
from rinkline.baseball_club_scoring import DIAMOND_SURFACES as DIAMOND_SURFACES
from rinkline.baseball_club_scoring import MEMBER_KINDS as MEMBER_KINDS
from rinkline.baseball_club_scoring import MERCY_AFTER_INNING as MERCY_AFTER_INNING
from rinkline.baseball_club_scoring import MERCY_RUNS as MERCY_RUNS
from rinkline.baseball_club_scoring import OUTS_PER_HALF as OUTS_PER_HALF
from rinkline.baseball_club_scoring import PITCH_LIMITS as PITCH_LIMITS
from rinkline.baseball_club_scoring import POSITIONS as POSITIONS
from rinkline.baseball_club_scoring import REFUND_TIERS as REFUND_TIERS
from rinkline.baseball_club_scoring import SCHEDULED_INNINGS as SCHEDULED_INNINGS
from rinkline.baseball_club_scoring import (
    batting_average_thousandths as batting_average_thousandths,
)
from rinkline.baseball_club_scoring import cancellation_refund_cents as cancellation_refund_cents
from rinkline.baseball_club_scoring import count_after_pitch as count_after_pitch
from rinkline.baseball_club_scoring import era_hundredths as era_hundredths
from rinkline.baseball_club_scoring import (
    fielding_percentage_thousandths as fielding_percentage_thousandths,
)
from rinkline.baseball_club_scoring import game_decided as game_decided
from rinkline.baseball_club_scoring import half_label as half_label
from rinkline.baseball_club_scoring import match_fee_cents as match_fee_cents
from rinkline.baseball_club_scoring import on_base_thousandths as on_base_thousandths
from rinkline.baseball_club_scoring import ops_thousandths as ops_thousandths
from rinkline.baseball_club_scoring import pitch_limit as pitch_limit
from rinkline.baseball_club_scoring import pitches_left as pitches_left
from rinkline.baseball_club_scoring import run_differential as run_differential
from rinkline.baseball_club_scoring import scheduled_innings as scheduled_innings
from rinkline.baseball_club_scoring import slugging_thousandths as slugging_thousandths
from rinkline.baseball_club_scoring import strikeout_share_bp as strikeout_share_bp
from rinkline.baseball_club_scoring import total_bases as total_bases
from rinkline.baseball_club_scoring import win_percentage_thousandths as win_percentage_thousandths
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of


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
