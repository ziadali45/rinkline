"""Domain layer for the darts league: boards, legs, checkouts.

Split from ``darts_league_services`` so validators and specs
read separately from the transactional service functions;
dart arithmetic and the checkout solver live in
``darts_league_scoring``, re-exported here. Scores are whole
points, fees integer cents, wear and averages basis points.
"""

from __future__ import annotations

from rinkline.darts_league_scoring import BOGEY_REMAINING as BOGEY_REMAINING
from rinkline.darts_league_scoring import BULL_HEIGHT_MM as BULL_HEIGHT_MM
from rinkline.darts_league_scoring import DIVISIONS as DIVISIONS
from rinkline.darts_league_scoring import FEE_CENTS as FEE_CENTS
from rinkline.darts_league_scoring import MAX_CHECKOUT as MAX_CHECKOUT
from rinkline.darts_league_scoring import OCHE_MM as OCHE_MM
from rinkline.darts_league_scoring import START_SCORES as START_SCORES
from rinkline.darts_league_scoring import _dart_options as _dart_options
from rinkline.darts_league_scoring import average_x100 as average_x100
from rinkline.darts_league_scoring import board_geometry_ok as board_geometry_ok
from rinkline.darts_league_scoring import checkout_possible as checkout_possible
from rinkline.darts_league_scoring import checkout_route as checkout_route
from rinkline.darts_league_scoring import dart_label as dart_label
from rinkline.darts_league_scoring import dart_points as dart_points
from rinkline.darts_league_scoring import match_fee_cents as match_fee_cents
from rinkline.darts_league_scoring import visit_outcome as visit_outcome
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

BOARD_KINDS = ("bristle", "electronic")
BOARD_STATUSES = ("available", "in_use", "under_repair", "retired")
PLAYER_STATUSES = ("active", "suspended", "left")
MATCH_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
LEG_STATUSES = ("in_progress", "completed", "abandoned")
FINE_STATUSES = ("issued", "paid", "waived")
WEAR_PASS_BP = 6_000
LOW_REMAINING = 40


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
