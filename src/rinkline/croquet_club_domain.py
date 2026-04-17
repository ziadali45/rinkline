"""Domain layer for croquet_club.

Constants and rules: the twelve-hoop order plus the peg,
roquet and croquet stroke sequence, handicap bisques, index
movement, lawn wear, fees, validators, and specs. The
transactional half lives in ``croquet_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

SURFACES = ("fine", "club", "rough")
MEMBER_KINDS = ("member", "guest", "junior")
PLAYER_STATUSES = ("active", "suspended", "retired")
MATCH_STATUSES = ("scheduled", "playing", "finished", "cancelled")
STROKE_KINDS = ("hoop", "roquet", "croquet", "continuation", "miss")
# Association croquet: six hoops run twice, penult and rover
# closing the second circuit, then the peg for thirteen points.
HOOP_SEQUENCE = (
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "1-back",
    "2-back",
    "3-back",
    "4-back",
    "penult",
    "rover",
    "peg",
)
POINTS_TO_PEG_OUT = len(HOOP_SEQUENCE)
# Match fee by lawn surface before the member share, in cents.
SURFACE_FEE_CENTS = {"fine": 900, "club": 700, "rough": 450}
MEMBER_BP = {"member": 10_000, "guest": 14_000, "junior": 6_000}
REFUND_TIERS = ((48, 9_000), (12, 5_000), (2, 2_500))
# A roquet earns the croquet stroke, which earns a continuation;
# a hoop earns one more stroke of the player's choosing.
EARNED_STROKES = {"hoop": 1, "roquet": 2, "croquet": 1, "continuation": 0, "miss": 0}


def next_hoop(points_scored: int) -> str:
    """Hoop a ball runs for next, peg last, from points banked."""
    if not 0 <= points_scored < POINTS_TO_PEG_OUT:
        raise ValidationError("points scored sit inside the thirteen-point game")
    return HOOP_SEQUENCE[points_scored]


def bisques_for(handicap_one: int, handicap_two: int) -> tuple[int, int]:
    """Full bisques each side receives from the handicap gap.

    The higher-handicap player receives the whole difference;
    the stronger player receives none, however wide the gap.
    Handicaps run from minus three (scratch-plus) to twenty.
    """
    for handicap in (handicap_one, handicap_two):
        if not -3 <= handicap <= 20:
            raise ValidationError("handicap runs from -3 to 20")
    gap = handicap_one - handicap_two
    return (max(0, gap), max(0, -gap))


def allowed_strokes(previous_kind: str | None, same_player: bool) -> tuple[str, ...]:
    """Strokes legal after the previous one, sequence enforced.

    A roquet must be followed by the croquet stroke and that by
    its continuation, both by the same player; anything else
    hands the turn over, and a fresh turn opens with a hoop
    attempt, a roquet, or a miss.
    """
    if previous_kind is not None and previous_kind not in STROKE_KINDS:
        raise ValidationError(f"stroke_kind must be one of {', '.join(STROKE_KINDS)}")
    if same_player and previous_kind == "roquet":
        return ("croquet",)
    if same_player and previous_kind == "croquet":
        return ("continuation", "hoop", "roquet", "miss")
    if same_player and previous_kind == "hoop":
        return ("hoop", "roquet", "miss")
    return ("hoop", "roquet", "miss")


def index_delta(won: bool, bisques_received: int, bisques_used: int) -> int:
    """Index points for a result, discounted by bisques spent.

    Beating a player who took bisques earns less the more of
    them were actually used; losing to them costs the mirror.
    """
    if bisques_received < 0 or not 0 <= bisques_used <= bisques_received:
        raise ValidationError("bisques used sit inside bisques received")
    base = max(4, 12 - bisques_used)
    return base if won else -base


def lawn_wear_bp(matches_played: int, surface: str) -> int:
    """Season wear in basis points; rough lawns wear fastest."""
    if matches_played < 0:
        raise ValidationError("matches played cannot be negative")
    rate = {"fine": 35, "club": 55, "rough": 90}
    if surface not in rate:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    return min(10_000, matches_played * rate[surface])


def match_fee_cents(surface: str, member_kind: str) -> int:
    """Exact match fee: lawn surface at the member share."""
    if surface not in SURFACE_FEE_CENTS:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return SURFACE_FEE_CENTS[surface] * MEMBER_BP[member_kind] // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled match fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_lawn(_store: Store, values: Record) -> None:
    if int(values["hoops_count"]) != 6:
        raise ValidationError("an association lawn stands six hoops")


def _check_match(store: Store, values: Record) -> None:
    if int(values["player_one_id"]) == int(values["player_two_id"]):
        raise ValidationError("a match needs two different players")
    if creating(values):
        lawn = store.get("croquet_lawns", int(values["lawn_id"]))
        if lawn["status"] != "in_service":
            raise ConflictError(f"lawn {lawn['code']} is {lawn['status']}")
        fee = match_fee_cents(str(lawn["surface"]), str(values["member_kind"]))
        require_computed(values, "fee_cents", fee)
        players = [
            store.get("croquet_players", int(values[key]))
            for key in ("player_one_id", "player_two_id")
        ]
        for player in players:
            if player["status"] != "active":
                raise ConflictError(f"player {player['code']} is {player['status']}")
        bisques = bisques_for(int(players[0]["handicap"]), int(players[1]["handicap"]))
        require_computed(values, "bisques_one", bisques[0])
        require_computed(values, "bisques_two", bisques[1])


def _check_turn(store: Store, values: Record) -> None:
    kind = str(values["stroke_kind"])
    if kind not in STROKE_KINDS:
        raise ValidationError(f"stroke_kind must be one of {', '.join(STROKE_KINDS)}")
    scored = 1 if kind == "hoop" and int(values["succeeded"]) else 0
    require_computed(values, "points", scored)
    if not creating(values):
        return
    match = store.get("croquet_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    if int(values["player_id"]) not in (int(match["player_one_id"]), int(match["player_two_id"])):
        raise ValidationError("that player is not in this match")
    if kind == "hoop" and int(values["succeeded"]):
        banked = (
            int(match["hoops_one"])
            if int(values["player_id"]) == int(match["player_one_id"])
            else int(match["hoops_two"])
        )
        if str(values["hoop_label"]) != next_hoop(banked):
            raise ValidationError(f"next hoop is {next_hoop(banked)}, not {values['hoop_label']}")


LAWN_SPEC = spec(
    "croquet_lawns",
    code=text(max_length=20),
    name=text(max_length=80),
    surface=text(choices=SURFACES),
    hoops_count=count(minimum=1, maximum=12),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_lawn,
)
PLAYER_SPEC = spec(
    "croquet_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    handicap=count(minimum=-3, maximum=20),
    index_points=count(minimum=0, maximum=5_000, default=1_000),
    status=status("active", PLAYER_STATUSES),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
MATCH_SPEC = spec(
    "croquet_matches",
    lawn_id=ref(),
    player_one_id=ref(),
    player_two_id=ref(),
    member_kind=text(choices=MEMBER_KINDS),
    starts_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    bisques_one=count(minimum=0, maximum=23, default=0),
    bisques_two=count(minimum=0, maximum=23, default=0),
    bisques_used_one=count(minimum=0, maximum=23, default=0),
    bisques_used_two=count(minimum=0, maximum=23, default=0),
    hoops_one=count(minimum=0, maximum=13, default=0),
    hoops_two=count(minimum=0, maximum=13, default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    status=status("scheduled", MATCH_STATUSES),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
TURN_SPEC = spec(
    "croquet_turns",
    match_id=ref(),
    player_id=ref(),
    stroke_kind=text(choices=STROKE_KINDS),
    hoop_label=text(max_length=12, required=False, default=""),
    succeeded=flag(),
    points=count(minimum=0, maximum=1),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_turn,
)
BISQUE_SPEC = spec(
    "croquet_bisques",
    match_id=ref(),
    player_id=ref(),
    remaining_after=count(minimum=0, maximum=23),
    after_turn_id=count(minimum=0, maximum=10_000_000, default=0),
    taken_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)


def quote_croquet(surface: str, member_kind: str, handicap_one: int, handicap_two: int) -> Record:
    """Exact fee and the bisques a handicap pairing carries."""
    bisques = bisques_for(handicap_one, handicap_two)
    return {
        "surface": surface,
        "fee_cents": match_fee_cents(surface, member_kind),
        "bisques_one": bisques[0],
        "bisques_two": bisques[1],
        "points_to_peg_out": POINTS_TO_PEG_OUT,
    }


SPECS = specs_of(LAWN_SPEC, PLAYER_SPEC, MATCH_SPEC, TURN_SPEC, BISQUE_SPEC)
