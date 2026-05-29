"""Domain layer for bowling_club.

Constants and rules: tenpin frame legality including the tenth
frame's extra ball, strike and spare scoring with lookahead,
handicap from a stated average, shoe sizes, fees, validators,
and specs. Pins are whole numbers and a pending strike scores
nothing until the balls that settle it have been rolled. The
transactional half lives in ``bowling_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

OIL_PATTERNS = ("house", "sport", "short", "long")
FRAMES_PER_GAME = 10
PINS_PER_FRAME = 10
# Handicap is ninety percent of the gap to a 220 average,
# floored, and capped so a beginner's allowance stays a
# leveller rather than a second score.
HANDICAP_BASE_AVERAGE = 220
HANDICAP_PERCENT = 90
HANDICAP_CAP_PINS = 180
MEMBER_KINDS = ("member", "guest", "junior")
ENTRY_FEE_CENTS = {"member": 700, "guest": 1_100, "junior": 400}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
# A league series is three games; the series average is the
# floored mean, stated exactly rather than rounded up kindly.
SERIES_GAMES = 3

Frame = tuple[int, int, int]


def handicap_pins(average_pins: int) -> int:
    """Ninety percent of the gap to 220, floored and capped."""
    if not 0 <= average_pins <= 300:
        raise ValidationError("average_pins must sit between 0 and 300")
    gap = HANDICAP_BASE_AVERAGE - average_pins
    if gap <= 0:
        return 0
    return min(gap * HANDICAP_PERCENT // 100, HANDICAP_CAP_PINS)


def validate_frame_rolls(frame_number: int, first: int, second: int, third: int) -> None:
    """Refuse a frame the pins cannot produce.

    Frames one to nine: a strike ends the frame, otherwise the
    two balls share one rack of ten. The tenth earns its third
    ball only with a strike or a spare, and after a strike the
    second and third balls share a rack unless the second is
    itself a strike.
    """
    if not 1 <= frame_number <= FRAMES_PER_GAME:
        raise ValidationError(f"frame_number must sit between 1 and {FRAMES_PER_GAME}")
    if min(first, second, third) < 0 or max(first, second, third) > PINS_PER_FRAME:
        raise ValidationError("a ball fells between 0 and 10 pins")
    if frame_number < FRAMES_PER_GAME:
        if third:
            raise ValidationError("only the tenth frame takes a third ball")
        if first == PINS_PER_FRAME and second:
            raise ValidationError("a strike ends the frame")
        if first < PINS_PER_FRAME and first + second > PINS_PER_FRAME:
            raise ValidationError("two balls share one rack of ten pins")
        return
    if first < PINS_PER_FRAME:
        if first + second > PINS_PER_FRAME:
            raise ValidationError("two balls share one rack of ten pins")
        if first + second < PINS_PER_FRAME and third:
            raise ValidationError("an open tenth frame takes no third ball")
    elif second < PINS_PER_FRAME and second + third > PINS_PER_FRAME:
        raise ValidationError("after a tenth-frame strike the last balls share a rack")


def _rolls(frames: tuple[Frame, ...]) -> list[int]:
    """Flatten recorded frames into the ball-by-ball sequence."""
    rolls: list[int] = []
    for index, (first, second, third) in enumerate(frames):
        if index < FRAMES_PER_GAME - 1:
            rolls.append(first)
            if first != PINS_PER_FRAME:
                rolls.append(second)
        else:
            rolls.extend((first, second, third))
    return rolls


def cumulative_scores(frames: tuple[Frame, ...]) -> tuple[int | None, ...]:
    """Running total after each frame, pending frames as None.

    A strike waits for the next two balls and a spare for the
    next one, so a frame can be recorded and still unscored;
    the running total only advances over settled frames.
    """
    if len(frames) > FRAMES_PER_GAME:
        raise ValidationError(f"a game has {FRAMES_PER_GAME} frames")
    for number, frame in enumerate(frames, start=1):
        validate_frame_rolls(number, *frame)
    rolls = _rolls(frames)
    scores: list[int | None] = []
    total = 0
    ball = 0
    settled = True
    for index, (first, second, third) in enumerate(frames):
        if index == FRAMES_PER_GAME - 1:
            frame_score: int | None = first + second + third
        elif first == PINS_PER_FRAME:
            following = rolls[ball + 1 : ball + 3]
            frame_score = PINS_PER_FRAME + sum(following) if len(following) == 2 else None
            ball += 1
        elif first + second == PINS_PER_FRAME:
            following = rolls[ball + 2 : ball + 3]
            frame_score = PINS_PER_FRAME + following[0] if following else None
            ball += 2
        else:
            frame_score = first + second
            ball += 2
        if frame_score is None or not settled:
            settled = False
            scores.append(None)
        else:
            total += frame_score
            scores.append(total)
    return tuple(scores)


def game_total_pins(frames: tuple[Frame, ...]) -> int:
    """Final scratch total of a complete game, settled frames only."""
    if len(frames) != FRAMES_PER_GAME:
        raise ValidationError(f"a complete game has {FRAMES_PER_GAME} frames")
    scores = cumulative_scores(frames)
    final = scores[-1]
    if final is None:  # pragma: no cover - a complete game always settles
        raise ValidationError("the game is not settled")
    return final


def entry_fee_cents(member_kind: str) -> int:
    """Exact game fee by member kind."""
    match member_kind:
        case "member" | "guest" | "junior":
            return ENTRY_FEE_CENTS[member_kind]
        case _:
            raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when a game is cancelled, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_game(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if not creating(values):
        return
    lane = store.get("bowl_lanes", int(values["lane_id"]))
    if lane["status"] != "in_service":
        raise ConflictError(f"lane {lane['code']} is {lane['status']}")
    bowler = store.get("bowl_bowlers", int(values["bowler_id"]))
    if bowler["status"] != "active":
        raise ConflictError(f"bowler {bowler['code']} is {bowler['status']}")
    require_computed(values, "handicap_pins", handicap_pins(int(bowler["average_pins"])))
    league = store.get("bowl_leagues", int(values["league_id"]))
    if league["status"] != "active":
        raise ConflictError(f"league {league['code']} is {league['status']}")


def _check_frame(store: Store, values: Record) -> None:
    validate_frame_rolls(
        int(values["frame_number"]),
        int(values["first_pins"]),
        int(values["second_pins"]),
        int(values["third_pins"]),
    )
    if not creating(values):
        return
    game = store.get("bowl_games", int(values["game_id"]))
    if game["status"] != "playing":
        raise ConflictError(f"game #{game['id']} is {game['status']}")
    taken = store.count("bowl_frames", {"game_id": int(values["game_id"]), "status": "recorded"})
    if int(values["frame_number"]) != taken + 1:
        raise ValidationError(f"next frame is number {taken + 1}")


LANE_SPEC = spec(
    "bowl_lanes",
    code=text(max_length=20),
    name=text(max_length=80),
    oil_pattern=text(choices=OIL_PATTERNS),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
BOWLER_SPEC = spec(
    "bowl_bowlers",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    average_pins=count(minimum=0, maximum=300),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
SHOE_SPEC = spec(
    "bowl_shoes",
    code=text(max_length=20),
    size_tenths=count(minimum=250, maximum=550),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
LEAGUE_SPEC = spec(
    "bowl_leagues",
    code=text(max_length=20),
    name=text(max_length=80),
    starts_at=stamp(),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
GAME_SPEC = spec(
    "bowl_games",
    lane_id=ref(),
    bowler_id=ref(),
    league_id=ref(),
    started_at=stamp(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    handicap_pins=count(minimum=0, maximum=HANDICAP_CAP_PINS, default=0),
    total_pins=count(minimum=0, maximum=300, default=0),
    total_with_handicap=count(minimum=0, maximum=600, default=0),
    status=status("scheduled", ("scheduled", "playing", "finished", "cancelled")),
    transitions={
        "scheduled": ("playing", "cancelled"),
        "playing": ("finished", "cancelled"),
    },
    validate=_check_game,
)
FRAME_SPEC = spec(
    "bowl_frames",
    game_id=ref(),
    frame_number=count(minimum=1, maximum=FRAMES_PER_GAME),
    rolled_at=stamp(),
    first_pins=count(minimum=0, maximum=10),
    second_pins=count(minimum=0, maximum=10, default=0),
    third_pins=count(minimum=0, maximum=10, default=0),
    cumulative_score=count(minimum=0, maximum=300, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_frame,
)


def quote_bowling(average_pins: int, member_kind: str, scratch_total: int) -> Record:
    """Handicap, handicapped total, and game fee for an average."""
    if not 0 <= scratch_total <= 300:
        raise ValidationError("scratch_total must sit between 0 and 300")
    handicap = handicap_pins(average_pins)
    return {
        "average_pins": average_pins,
        "handicap_pins": handicap,
        "total_with_handicap": scratch_total + handicap,
        "fee_cents": entry_fee_cents(member_kind),
        "frames_per_game": FRAMES_PER_GAME,
    }


SPECS = specs_of(LANE_SPEC, BOWLER_SPEC, SHOE_SPEC, LEAGUE_SPEC, GAME_SPEC, FRAME_SPEC)


def series_total(game_totals: tuple[int, ...]) -> int:
    """Scratch total of a complete three-game series."""
    if len(game_totals) != SERIES_GAMES:
        raise ValidationError(f"a series is {SERIES_GAMES} games")
    if any(not 0 <= total <= 300 for total in game_totals):
        raise ValidationError("game totals sit between 0 and 300")
    return sum(game_totals)


def series_average(game_totals: tuple[int, ...]) -> int:
    """Floored mean game of a complete series."""
    return series_total(game_totals) // SERIES_GAMES


def spare_conversion_bp(spares: int, spare_chances: int) -> int:
    """Spare conversion share in basis points, exact arithmetic."""
    if spare_chances < 1:
        raise ValidationError("spare_chances must be positive")
    if not 0 <= spares <= spare_chances:
        raise ValidationError("spares must sit inside spare chances")
    return spares * 10_000 // spare_chances
