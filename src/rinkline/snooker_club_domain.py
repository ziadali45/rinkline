"""Domain layer for snooker_club.

Constants and rules: ball values, the red-colour alternation a
break must follow, the closing colour sequence, foul points,
handicap starts, fees, validators, and specs. A colour potted
while reds remain is respotted, so it may appear again after the
next red; once the reds are gone the colours fall in value order
and never return. The transactional half lives in
``snooker_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

BALL_POINTS = {
    "red": 1,
    "yellow": 2,
    "green": 3,
    "brown": 4,
    "blue": 5,
    "pink": 6,
    "black": 7,
}
COLOUR_SEQUENCE = ("yellow", "green", "brown", "blue", "pink", "black")
REDS_PER_FRAME = 15
MAXIMUM_BREAK = 147
# A handicap start is the difference in stated handicaps, capped
# so a frame is levelled rather than decided before the break-off.
HANDICAP_CAP_POINTS = 40
MEMBER_KINDS = ("member", "guest", "junior")
SNOOKER_FEE_CENTS = {"member": 900, "guest": 1_400, "junior": 500}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
CLOTH_COLOURS = ("green", "blue", "grey")


def ball_points(colour: str) -> int:
    """Points for one potted ball, by colour."""
    if colour not in BALL_POINTS:
        raise ValidationError(f"ball colour must be one of {', '.join(BALL_POINTS)}")
    return BALL_POINTS[colour]


def foul_points(colour: str) -> int:
    """Foul award: four points, or the ball's value if higher."""
    return max(4, ball_points(colour))


def parse_break(colours: str) -> tuple[str, ...]:
    """Split a comma-spelled break into its ball colours."""
    parts = tuple(part.strip().lower() for part in colours.split(",") if part.strip())
    if not parts:
        raise ValidationError("a break names at least one ball")
    for part in parts:
        ball_points(part)
    return parts


def break_points(colours: tuple[str, ...]) -> int:
    """Score a break, refusing any order the table cannot produce.

    Reds and colours alternate while reds remain; a colour after
    the last red opens the closing sequence, which then runs
    yellow to black with no ball repeated or skipped. A break may
    stop anywhere — the visit ends when the player misses — but
    it may not jump the sequence on the way.
    """
    reds_left = REDS_PER_FRAME
    expect = "red"
    closing = 0
    total = 0
    for colour in colours:
        if expect == "done":
            raise ValidationError("nothing follows the final black")
        if expect == "red":
            if colour != "red":
                raise ValidationError(f"expected a red, not the {colour}")
            reds_left -= 1
            expect = "colour"
        elif expect == "colour":
            if colour == "red":
                raise ValidationError("a colour follows a red, not another red")
            expect = "red" if reds_left else "closing"
        else:
            wanted = COLOUR_SEQUENCE[closing]
            if colour != wanted:
                raise ValidationError(f"colours close in order: expected the {wanted}")
            closing += 1
            if closing == len(COLOUR_SEQUENCE):
                expect = "done"
        total += BALL_POINTS[colour]
    if total > MAXIMUM_BREAK:
        raise ValidationError(f"a break scores at most {MAXIMUM_BREAK}")
    return total


def reds_remaining(colours: tuple[str, ...]) -> int:
    """Reds still on the table after a stated break."""
    break_points(colours)
    return REDS_PER_FRAME - colours.count("red")


def handicap_start_points(player_handicap: int, opponent_handicap: int) -> int:
    """Start given to the weaker player, capped at forty points."""
    for value in (player_handicap, opponent_handicap):
        if not -20 <= value <= 80:
            raise ValidationError("handicaps sit between -20 and 80 points")
    return min(abs(player_handicap - opponent_handicap), HANDICAP_CAP_POINTS)


def frame_winner(points: int, opponent_points: int) -> str:
    """Which side takes a frame; level scores need a re-spotted black."""
    if min(points, opponent_points) < 0:
        raise ValidationError("frame points cannot be negative")
    if points == opponent_points:
        raise ValidationError("a level frame is settled on a re-spotted black, not recorded drawn")
    return "player" if points > opponent_points else "opponent"


def match_fee_cents(member_kind: str) -> int:
    """Table fee for a match, by member kind."""
    if member_kind not in SNOOKER_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return SNOOKER_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund for a cancelled match, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_match(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", match_fee_cents(str(values["member_kind"])))
    if int(values["player_id"]) == int(values["opponent_id"]):
        raise ValidationError("a player cannot play themselves")
    if not creating(values):
        return
    table = store.get("snk_tables", int(values["table_id"]))
    if table["status"] != "in_service":
        raise ConflictError(f"table {table['code']} is {table['status']}")
    starts = []
    for key in ("player_id", "opponent_id"):
        player = store.get("snk_players", int(values[key]))
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")
        starts.append(int(player["handicap_points"]))
    require_computed(values, "handicap_start", handicap_start_points(starts[0], starts[1]))


def _check_frame(store: Store, values: Record) -> None:
    frame_winner(int(values["points"]), int(values["opponent_points"]))
    if int(values["highest_break"]) > max(int(values["points"]), int(values["opponent_points"])):
        raise ValidationError("the highest break cannot exceed the frame score")
    if not creating(values):
        return
    match = store.get("snk_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    taken = store.count("snk_frames", {"match_id": int(values["match_id"]), "status": "recorded"})
    if int(values["frame_number"]) != taken + 1:
        raise ValidationError(f"next frame is number {taken + 1}")


def _check_break(store: Store, values: Record) -> None:
    colours = parse_break(str(values["colours"]))
    require_computed(values, "points", break_points(colours))
    require_computed(values, "reds_remaining", reds_remaining(colours))
    if not creating(values):
        return
    match = store.get("snk_matches", int(values["match_id"]))
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is not playing: {match['status']}")
    if int(values["player_id"]) not in (int(match["player_id"]), int(match["opponent_id"])):
        raise ValidationError("only the two match players can make a break in it")


TABLE_SPEC = spec(
    "snk_tables",
    code=text(max_length=20),
    name=text(max_length=80),
    cloth_colour=text(choices=CLOTH_COLOURS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions=SERVICE_TRANSITIONS,
    unique=("code",),
)
PLAYER_SPEC = spec(
    "snk_players",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    handicap_points=count(minimum=-20, maximum=80),
    best_break=count(minimum=0, maximum=MAXIMUM_BREAK, default=0),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
CUE_SPEC = spec(
    "snk_cues",
    code=text(max_length=20),
    weight_grams=count(minimum=300, maximum=700),
    tip_tenths_mm=count(minimum=70, maximum=120),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
MATCH_SPEC = spec(
    "snk_matches",
    table_id=ref(),
    player_id=ref(),
    opponent_id=ref(),
    starts_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    member_kind=text(choices=MEMBER_KINDS),
    handicap_start=count(minimum=0, maximum=HANDICAP_CAP_POINTS, default=0),
    target_frames=count(minimum=1, maximum=35),
    frames_won=count(minimum=0, maximum=35, default=0),
    opponent_frames=count(minimum=0, maximum=35, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={"scheduled": ("playing", "cancelled"), "playing": ("finished", "cancelled")},
    validate=_check_match,
)
FRAME_SPEC = spec(
    "snk_frames",
    match_id=ref(),
    frame_number=count(minimum=1, maximum=35),
    points=count(minimum=0, maximum=200),
    opponent_points=count(minimum=0, maximum=200),
    highest_break=count(minimum=0, maximum=MAXIMUM_BREAK, default=0),
    played_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_frame,
)
BREAK_SPEC = spec(
    "snk_breaks",
    match_id=ref(),
    player_id=ref(),
    colours=text(max_length=400),
    points=count(minimum=0, maximum=MAXIMUM_BREAK, default=0),
    reds_remaining=count(minimum=0, maximum=REDS_PER_FRAME, default=REDS_PER_FRAME),
    made_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_break,
)


def quote_snooker(player_handicap: int, opponent_handicap: int, member_kind: str) -> Record:
    """Handicap start and match fee for a pairing."""
    return {
        "handicap_start": handicap_start_points(player_handicap, opponent_handicap),
        "fee_cents": match_fee_cents(member_kind),
        "maximum_break": MAXIMUM_BREAK,
        "foul_on_black": foul_points("black"),
    }


SPECS = specs_of(TABLE_SPEC, PLAYER_SPEC, CUE_SPEC, MATCH_SPEC, FRAME_SPEC, BREAK_SPEC)
