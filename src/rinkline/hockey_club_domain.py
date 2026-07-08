"""Domain layer for hockey_club: cards and penalty corners.

Constants and rules: four fifteen-minute quarters, the three
ways a goal can arrive, green and yellow card suspensions
with a red card ending a player's match, the second yellow
that must be shown as red, league points, fees, validators,
and specs. Goal totals are counted from the recorded goals
in SQL, never typed in. The transactional half lives in
``hockey_club_services`` and the table in
``hockey_club_reports``.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, recorded_spec, ref, spec, stamp, status, text
from rinkline.store_spec import (
    SERVICE_TRANSITIONS,
    match_spec,
    player_spec,
    require_computed,
    require_playing,
    team_spec,
)
from rinkline.store_spec import check_fixture as _check_fixture
from rinkline.store_spec import creating as _creating
from rinkline.store_spec import specs_of as _specs_of
from rinkline.units import notice_refund_cents, rate_bp, share_bp

PITCH_SURFACES = ("water_based", "sand_dressed", "sand_filled")
MEMBER_KINDS = ("member", "guest", "junior")
POSITIONS = ("goalkeeper", "defender", "midfielder", "forward")
STICK_BOWS = ("low_bow", "mid_bow", "pro_bow")
GOAL_KINDS = ("field_goal", "penalty_corner", "penalty_stroke")
CARD_KINDS = ("green", "yellow", "red")
# A green card sits a player out for two minutes, a yellow
# for five, and a red for the rest of the match.
CARD_SUSPENSION_MINUTES = {"green": 2, "yellow": 5}
QUARTERS = 4
QUARTER_MINUTES = 15
MATCH_MINUTES = QUARTERS * QUARTER_MINUTES
WIN_POINTS = 3
DRAW_POINTS = 1
HOCKEY_FEE_CENTS = {"member": 1_100, "guest": 1_600, "junior": 550}
REFUND_TIERS = ((288, 9_000), (144, 5_000), (36, 2_500))


def quarter_of(minute: int) -> int:
    """Quarter a match minute falls in, one to four.

    Minutes run nought to fifty-nine: the sixtieth minute is
    the hooter, and play recorded past it is refused.
    """
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"minute sits between 0 and {MATCH_MINUTES - 1}")
    return minute // QUARTER_MINUTES + 1


def card_return_minute(kind: str, minute: int) -> int:
    """Minute a carded player may return to the pitch.

    Green and yellow suspensions run their stated minutes,
    capped at the hooter; a red card returns nobody, so the
    return minute is the end of the match itself.
    """
    if kind not in CARD_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(CARD_KINDS)}")
    if not 0 <= minute < MATCH_MINUTES:
        raise ValidationError(f"card minute sits between 0 and {MATCH_MINUTES - 1}")
    if kind == "red":
        return MATCH_MINUTES
    return min(MATCH_MINUTES, minute + CARD_SUSPENSION_MINUTES[kind])


def suspension_minutes(green_cards: int, yellow_cards: int) -> int:
    """Total minutes sat out for a hand of green and yellow cards."""
    if min(green_cards, yellow_cards) < 0:
        raise ValidationError("card counts cannot be negative")
    return (
        green_cards * CARD_SUSPENSION_MINUTES["green"]
        + yellow_cards * CARD_SUSPENSION_MINUTES["yellow"]
    )


def league_points(goals_for: int, goals_against: int) -> int:
    """League points for one side: three, one, or nothing."""
    if min(goals_for, goals_against) < 0:
        raise ValidationError("goal counts cannot be negative")
    if goals_for > goals_against:
        return WIN_POINTS
    return DRAW_POINTS if goals_for == goals_against else 0


def match_fee_cents(member_kind: str) -> int:
    """Pitch fee for a match, by member kind."""
    if member_kind not in HOCKEY_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return HOCKEY_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Pitch fee returned when a fixture is called off."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    _check_fixture(store, values, "hoc_pitches", "pitch_id", "hoc_teams")


def _check_goal(store: Store, values: Record) -> None:
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not _creating(values):
        return
    match = require_playing(store, "hoc_matches", int(values["match_id"]))
    if int(values["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only the two match teams can score in it")
    scorer = store.get("hoc_players", int(values["scorer_id"]))
    if int(scorer["team_id"]) != int(values["team_id"]):
        raise ValidationError("the scorer must belong to the scoring team")
    previous = store.latest(
        "hoc_goals", where={"match_id": int(values["match_id"]), "status": "recorded"}, order="id"
    )
    if previous is not None and int(values["minute"]) < int(previous["minute"]):
        raise ValidationError("goal minutes do not run backwards")


def _check_card(store: Store, values: Record) -> None:
    require_computed(
        values, "return_minute", card_return_minute(str(values["kind"]), int(values["minute"]))
    )
    if not _creating(values):
        return
    match = require_playing(store, "hoc_matches", int(values["match_id"]))
    player = store.get("hoc_players", int(values["player_id"]))
    if int(player["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only match players can be carded in it")
    shown = store.count(
        "hoc_cards",
        {
            "match_id": int(values["match_id"]),
            "player_id": int(values["player_id"]),
            "kind": "yellow",
            "status": "recorded",
        },
    )
    if values["kind"] == "yellow" and shown >= 1:
        raise ValidationError("a second yellow card is shown as a red")
    sent_off = store.count(
        "hoc_cards",
        {
            "match_id": int(values["match_id"]),
            "player_id": int(values["player_id"]),
            "kind": "red",
            "status": "recorded",
        },
    )
    if sent_off:
        raise ValidationError("a sent-off player takes no further card")


def _check_corner(store: Store, values: Record) -> None:
    require_computed(values, "quarter", quarter_of(int(values["minute"])))
    if not _creating(values):
        return
    match = require_playing(store, "hoc_matches", int(values["match_id"]))
    if int(values["team_id"]) not in (int(match["home_team_id"]), int(match["away_team_id"])):
        raise ValidationError("only the two match teams can win a penalty corner")


PITCH_SPEC = spec(
    "hoc_pitches",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=PITCH_SURFACES),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
TEAM_SPEC = team_spec("hoc_teams")
PLAYER_SPEC = player_spec("hoc_players", POSITIONS)
STICK_SPEC = spec(
    "hoc_sticks",
    code=text(max_length=20),
    length_cm=count(minimum=80, maximum=100),
    bow=text(choices=STICK_BOWS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
MATCH_SPEC = match_spec(
    "hoc_matches",
    "pitch_id",
    _check_match,
    (("home_goals", 100), ("away_goals", 100)),
    MEMBER_KINDS,
)
GOAL_SPEC = recorded_spec(
    "hoc_goals",
    match_id=ref(),
    team_id=ref(),
    scorer_id=ref(),
    kind=text(choices=GOAL_KINDS),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    scored_at=stamp(),
    validate=_check_goal,
)
CARD_SPEC = spec(
    "hoc_cards",
    match_id=ref(),
    player_id=ref(),
    kind=text(choices=CARD_KINDS),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    return_minute=count(minimum=0, maximum=MATCH_MINUTES, default=0),
    offence=text(max_length=80),
    carded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_card,
)
CORNER_SPEC = spec(
    "hoc_penalty_corners",
    match_id=ref(),
    team_id=ref(),
    minute=count(minimum=0, maximum=MATCH_MINUTES - 1),
    quarter=count(minimum=1, maximum=QUARTERS, default=1),
    outcome=text(choices=("goal", "no_goal")),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_corner,
)


def quote_hockey(green_cards: int, yellow_cards: int, member_kind: str) -> Record:
    """Minutes sat out for a hand of cards, plus the pitch fee."""
    return {
        "suspension_minutes": suspension_minutes(green_cards, yellow_cards),
        "green_card_minutes": CARD_SUSPENSION_MINUTES["green"],
        "yellow_card_minutes": CARD_SUSPENSION_MINUTES["yellow"],
        "quarters": QUARTERS,
        "fee_cents": match_fee_cents(member_kind),
    }


SPECS = _specs_of(
    PITCH_SPEC, TEAM_SPEC, PLAYER_SPEC, STICK_SPEC, MATCH_SPEC, GOAL_SPEC, CARD_SPEC, CORNER_SPEC
)


def penalty_corner_bp(scored: int, awarded: int) -> int:
    """Penalty corners converted, in basis points."""
    return share_bp(scored, awarded, "corners scored sit between zero and awarded")


def corner_goal_share_bp(corner_goals: int, total_goals: int) -> int:
    """Share of goals arriving from penalty corners."""
    return share_bp(corner_goals, total_goals, "corner goals sit between zero and the total")


def strike_rate_bp(goals: int, matches: int) -> int:
    """Goals per match in basis points: 30000 is three a match."""
    return rate_bp(goals, matches, "goals and matches cannot be negative")


def result_band(goals_for: int, goals_against: int) -> str:
    """Win, draw, or defeat, with a shutout named when kept."""
    if min(goals_for, goals_against) < 0:
        raise ValidationError("goal counts cannot be negative")
    if goals_for > goals_against:
        return "shutout_win" if goals_against == 0 else "win"
    if goals_for == goals_against:
        return "goalless_draw" if goals_for == 0 else "draw"
    return "defeat"


def card_rate_bp(cards: int, matches: int) -> int:
    """Cards per match in basis points: 20000 is two a match."""
    return rate_bp(cards, matches, "cards and matches cannot be negative")


def scorer_share_bp(player_goals: int, team_goals: int) -> int:
    """One scorer's share of the team total, basis points."""
    return share_bp(player_goals, team_goals, "player goals sit between zero and the team total")
