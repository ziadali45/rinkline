"""Domain layer for the darts league: boards, legs, checkouts.

Split from ``darts_league_services`` so the declarative half —
dart arithmetic, the checkout solver, validators, and specs —
reads separately from the transactional service functions;
``darts_league`` wires the CLI. Scores are whole points, fees
integer cents, wear and averages basis points or hundredths.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BOARD_KINDS = ("bristle", "electronic")
DIVISIONS = ("premier", "first", "second")
START_SCORES = (301, 501, 701)
BOARD_STATUSES = ("available", "in_use", "under_repair", "retired")
PLAYER_STATUSES = ("active", "suspended", "left")
MATCH_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
LEG_STATUSES = ("in_progress", "completed", "abandoned")
FINE_STATUSES = ("issued", "paid", "waived")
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
WEAR_PASS_BP = 6_000
LOW_REMAINING = 40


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


def _check_match(store: Store, values: Record) -> None:
    board = store.get("darts_boards", int(values["board_id"]))
    home = store.get("darts_players", int(values["home_player_id"]))
    away = store.get("darts_players", int(values["away_player_id"]))
    if int(values["home_player_id"]) == int(values["away_player_id"]):
        raise ValidationError("a player cannot play themselves")
    if int(values["start_score"]) not in START_SCORES:
        raise ValidationError(f"start_score must be one of {START_SCORES}")
    require_order(
        parse_ts(str(values["starts_at"]), "starts_at"),
        parse_ts(str(values["ends_at"]), "ends_at"),
        "darts match",
    )
    require_computed(
        values, "fee_cents", match_fee_cents(str(home["division"]), int(values["legs_to_win"]))
    )
    if not creating(values):
        return
    if board["status"] in ("under_repair", "retired"):
        raise ConflictError(f"board is {board['status']}")
    for player in (home, away):
        if player["status"] != "active":
            raise ConflictError(f"player {player['name']} is {player['status']}")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for field, label in (
        ("board_id", "board"),
        ("home_player_id", "home player"),
        ("away_player_id", "away player"),
    ):
        clash = store.overlapping("darts_matches", starts, ends, where={field: int(values[field])})
        if clash is not None:
            raise ConflictError(f"{label} already in match #{clash['id']} then")


def _check_leg(store: Store, values: Record) -> None:
    match = store.get("darts_matches", int(values["match_id"]))
    if int(values["starter_id"]) not in (
        int(match["home_player_id"]),
        int(match["away_player_id"]),
    ):
        raise ValidationError("leg starter is not playing this match")
    start = int(match["start_score"])
    if creating(values) and (int(values["home_remaining"]), int(values["away_remaining"])) != (
        start,
        start,
    ):
        raise ValidationError("a leg starts both players at the match start score")
    if creating(values) and match["status"] != "in_progress":
        raise ConflictError(f"match is {match['status']}; legs need it in progress")


def _check_visit(store: Store, values: Record) -> None:
    leg = store.get("darts_legs", int(values["leg_id"]))
    match = store.get("darts_matches", int(leg["match_id"]))
    total = sum(
        dart_points(int(values[f"dart{n}_segment"]), int(values[f"dart{n}_multiplier"]))
        for n in (1, 2, 3)
    )
    require_computed(values, "total", total)
    if not creating(values):
        return
    if leg["status"] != "in_progress":
        raise ConflictError(f"leg is {leg['status']}")
    home_id, away_id = int(match["home_player_id"]), int(match["away_player_id"])
    player_id = int(values["player_id"])
    if player_id not in (home_id, away_id):
        raise ValidationError("visitor is not playing this match")
    thrown = store.count("darts_visits", {"leg_id": leg["id"], "status": "recorded"})
    starter = int(leg["starter_id"])
    expected = starter if thrown % 2 == 0 else (away_id if starter == home_id else home_id)
    if player_id != expected:
        raise ConflictError(f"visit {thrown + 1} belongs to player #{expected}")
    remaining = int(leg["home_remaining"] if player_id == home_id else leg["away_remaining"])
    after, bust, _out = visit_outcome(remaining, total, bool(int(values["checkout_double"])))
    require_computed(values, "remaining_after", after)
    require_computed(values, "bust", 1 if bust else 0)


def _check_inspection(store: Store, values: Record) -> None:
    store.get("darts_boards", int(values["board_id"]))
    passed = int(values["wear_bp"]) >= WEAR_PASS_BP and board_geometry_ok(
        int(values["bull_height_mm"]), int(values["oche_mm"])
    )
    require_computed(values, "passed", 1 if passed else 0)


def _check_fine(store: Store, values: Record) -> None:
    match = store.get("darts_matches", int(values["match_id"]))
    if int(values["player_id"]) not in (
        int(match["home_player_id"]),
        int(match["away_player_id"]),
    ):
        raise ValidationError("fine player is not in this match")


BOARD_SPEC = spec(
    "darts_boards",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=BOARD_KINDS),
    status=status("available", BOARD_STATUSES),
    unique=("code",),
    transitions={
        "available": ("in_use", "under_repair", "retired"),
        "in_use": ("available", "under_repair"),
        "under_repair": ("available", "retired"),
    },
)

PLAYER_SPEC = spec(
    "darts_players",
    name=text(),
    email=email("email"),
    division=text(choices=DIVISIONS),
    joined_at=stamp(),
    status=status("active", PLAYER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

MATCH_SPEC = spec(
    "darts_matches",
    board_id=ref(),
    home_player_id=ref(),
    away_player_id=ref(),
    winner_id=count(minimum=1, required=False),
    starts_at=stamp(),
    ends_at=stamp(),
    start_score=count(minimum=301, maximum=701),
    legs_to_win=count(minimum=1, maximum=11),
    fee_cents=money(),
    status=status("scheduled", MATCH_STATUSES),
    transitions={
        "scheduled": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    validate=_check_match,
)

LEG_SPEC = spec(
    "darts_legs",
    match_id=ref(),
    leg_number=count(minimum=1, maximum=21),
    starter_id=ref(),
    winner_id=count(minimum=1, required=False),
    home_remaining=count(minimum=0, maximum=701),
    away_remaining=count(minimum=0, maximum=701),
    status=status("in_progress", LEG_STATUSES),
    transitions={"in_progress": ("completed", "abandoned")},
    validate=_check_leg,
)

VISIT_SPEC = recorded_spec(
    "darts_visits",
    leg_id=ref(),
    player_id=ref(),
    thrown_at=stamp(),
    dart1_segment=count(minimum=0, maximum=25),
    dart1_multiplier=count(minimum=1, maximum=3),
    dart2_segment=count(minimum=0, maximum=25),
    dart2_multiplier=count(minimum=1, maximum=3),
    dart3_segment=count(minimum=0, maximum=25),
    dart3_multiplier=count(minimum=1, maximum=3),
    total=count(minimum=0, maximum=180),
    remaining_after=count(minimum=0, maximum=701),
    checkout_double=flag(),
    bust=flag(),
    validate=_check_visit,
)

PRACTICE_SPEC = recorded_spec(
    "darts_practice",
    player_id=ref(),
    practiced_at=stamp(),
    visits=count(minimum=1, maximum=1_000),
    points=count(minimum=0, maximum=180_000),
    checkouts_hit=count(minimum=0, maximum=1_000),
    checkouts_tried=count(minimum=0, maximum=1_000),
)

INSPECTION_SPEC = recorded_spec(
    "darts_inspections",
    board_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    wear_bp=count(minimum=0, maximum=10_000),
    bull_height_mm=count(minimum=1_000, maximum=2_500),
    oche_mm=count(minimum=1_500, maximum=3_500),
    passed=count(minimum=0, maximum=1),
    validate=_check_inspection,
)

FINE_SPEC = spec(
    "darts_fines",
    match_id=ref(),
    player_id=ref(),
    reason=text(max_length=120),
    amount_cents=money(),
    issued_at=stamp(),
    status=status("issued", FINE_STATUSES),
    transitions={"issued": ("paid", "waived")},
    validate=_check_fine,
)

SPECS = specs_of(
    BOARD_SPEC,
    PLAYER_SPEC,
    MATCH_SPEC,
    LEG_SPEC,
    VISIT_SPEC,
    PRACTICE_SPEC,
    INSPECTION_SPEC,
    FINE_SPEC,
)
