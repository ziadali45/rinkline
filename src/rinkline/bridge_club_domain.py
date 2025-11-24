"""Domain layer for the bridge club: duplicate scoring and deals.

Split from ``bridge_club_services`` so the declarative half —
contract scoring, the vulnerability cycle, matchpoints, IMPs,
validators, and specs — reads separately from the transactional
services; ``bridge_club`` wires the CLI. Scores are whole
points, fees integer cents, percentages basis points.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points

GRADES = ("master", "expert", "club", "novice")
MOVEMENTS = ("mitchell", "howell", "barometer")
DIRECTIONS = ("north_south", "east_west")
STRAINS = ("clubs", "diamonds", "hearts", "spades", "no_trump")
DOUBLE_STATES = ("undoubled", "doubled", "redoubled")
DEALERS = ("north", "east", "south", "west")
# The sixteen-board vulnerability cycle, board 1 first: each row
# of four boards rotates the none/NS/EW/both order by one seat.
_VULNERABILITIES = ("none", "ns", "ew", "both")
VULNERABILITY_CYCLE = tuple(_VULNERABILITIES[(board // 4 + board % 4) % 4] for board in range(16))
TABLE_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PAIR_STATUSES = ("active", "suspended", "dissolved")
SESSION_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
ENTRY_STATUSES = ("entered", "checked_in", "withdrawn")
DEAL_STATUSES = ("unplayed", "in_play", "scored")
DECK_STATUSES = ("available", "in_use", "quarantined", "retired")
# Session fee per pair in cents by movement; barometer nights
# need a scorer at every table, so they cost the most.
FEE_CENTS = {"mitchell": 500, "howell": 600, "barometer": 800}
# IMP thresholds: a score difference at or over the bound earns
# the index's IMPs, the standard international table.
_IMP_BOUNDS_LOW = (0, 20, 50, 90, 130, 170, 220, 270, 320, 370, 430, 500, 600, 750, 900)
_IMP_BOUNDS_HIGH = (1100, 1300, 1500, 1750, 2000, 2250, 2500, 3000, 3500, 4000)
IMP_BOUNDS = _IMP_BOUNDS_LOW + _IMP_BOUNDS_HIGH


def dealer_for_board(board_number: int) -> str:
    """Dealer rotates north, east, south, west by board number."""
    if board_number < 1:
        raise ValidationError("board_number must be positive")
    return DEALERS[(board_number - 1) % 4]


def vulnerability_for_board(board_number: int) -> str:
    """Vulnerability from the sixteen-board duplicate cycle."""
    if board_number < 1:
        raise ValidationError("board_number must be positive")
    return VULNERABILITY_CYCLE[(board_number - 1) % 16]


def _trick_value(level: int, strain: str) -> int:
    """Contract trick score before doubling, game line at 100."""
    if strain in ("clubs", "diamonds"):
        return level * 20
    if strain in ("hearts", "spades"):
        return level * 30
    return 40 + (level - 1) * 30


def _undertrick_penalty(under: int, double_state: str, vulnerable: bool) -> int:
    """Penalty points the declaring side pays for going down."""
    if double_state == "undoubled":
        return under * (100 if vulnerable else 50)
    steps = [200, 300] if vulnerable else [100, 200, 200]
    penalty = 0
    for index in range(under):
        penalty += steps[index] if index < len(steps) else 300
    return penalty * (2 if double_state == "redoubled" else 1)


def contract_score(
    level: int, strain: str, double_state: str, tricks_taken: int, vulnerable: bool
) -> int:
    """Duplicate score for the declaring side, signed.

    Trick score decides game (100+) or partscore; slams, the
    insult for making a doubled contract, and overtricks at
    their doubled rates all stack exactly as the Laws state.
    """
    if not 1 <= level <= 7:
        raise ValidationError(f"contract level must sit 1-7: {level}")
    if strain not in STRAINS:
        raise ValidationError(f"strain must be one of {', '.join(STRAINS)}: {strain!r}")
    if double_state not in DOUBLE_STATES:
        raise ValidationError(f"double_state must be one of {', '.join(DOUBLE_STATES)}")
    if not 0 <= tricks_taken <= 13:
        raise ValidationError(f"tricks_taken must sit 0-13: {tricks_taken}")
    target = 6 + level
    if tricks_taken < target:
        return -_undertrick_penalty(target - tricks_taken, double_state, vulnerable)
    multiplier = {"undoubled": 1, "doubled": 2, "redoubled": 4}[double_state]
    trick_score = _trick_value(level, strain) * multiplier
    score = trick_score
    score += (500 if vulnerable else 300) if trick_score >= 100 else 50
    if level == 6:
        score += 750 if vulnerable else 500
    if level == 7:
        score += 1_500 if vulnerable else 1_000
    score += {"undoubled": 0, "doubled": 50, "redoubled": 100}[double_state]
    over = tricks_taken - target
    if double_state == "undoubled":
        per_over = 20 if strain in ("clubs", "diamonds") else 30
    else:
        per_over = (200 if vulnerable else 100) * (2 if double_state == "redoubled" else 1)
    return score + over * per_over


def score_for_ns(
    level: int,
    strain: str,
    double_state: str,
    tricks_taken: int,
    declarer_side: str,
    vulnerability: str,
) -> int:
    """A result's score from north-south's side of the scoresheet."""
    if declarer_side not in ("ns", "ew"):
        raise ValidationError("declarer_side must be ns or ew")
    vulnerable = vulnerability in ("both", declarer_side)
    score = contract_score(level, strain, double_state, tricks_taken, vulnerable)
    return score if declarer_side == "ns" else -score


def imps_for_difference(difference: int) -> int:
    """International Match Points for a score difference, signed."""
    sign = -1 if difference < 0 else 1
    magnitude = abs(difference)
    imps = 0
    for bound in IMP_BOUNDS[1:]:
        if magnitude >= bound:
            imps += 1
    return sign * imps


def matchpoints_x2(scores: list[int], score: int) -> int:
    """Doubled matchpoints: two per pair beaten, one per tie.

    Doubled so a tie never forces a fraction onto the sheet;
    the top on a board played n times is 2(n-1).
    """
    return sum(2 if score > other else 1 if score == other else 0 for other in scores) - 1


def percentage_bp(matchpoints_x2_total: int, top_x2_total: int) -> int:
    """A pair's session percentage in basis points of the top."""
    if top_x2_total < 1:
        raise ValidationError("a percentage needs at least one scored board")
    return basis_points(matchpoints_x2_total, top_x2_total, "top matchpoints")


def session_fee_cents(movement: str, boards_planned: int) -> int:
    """Per-pair session fee; long sessions carry a board levy."""
    if movement not in FEE_CENTS:
        raise ValidationError(f"movement must be one of {', '.join(MOVEMENTS)}: {movement!r}")
    if not 1 <= boards_planned <= 36:
        raise ValidationError("boards_planned must sit 1-36")
    return FEE_CENTS[movement] + max(0, boards_planned - 24) * 10


def _check_pair(store: Store, values: Record) -> None:
    first = store.get("bridge_members", int(values["first_member_id"]))
    second = store.get("bridge_members", int(values["second_member_id"]))
    if int(values["first_member_id"]) == int(values["second_member_id"]):
        raise ValidationError("a pair is two different members")
    if creating(values):
        for member in (first, second):
            if member["status"] != "active":
                raise ConflictError(f"member {member['name']} is {member['status']}")


def _check_session(store: Store, values: Record) -> None:
    require_order(
        parse_ts(str(values["starts_at"]), "starts_at"),
        parse_ts(str(values["ends_at"]), "ends_at"),
        "bridge session",
    )
    require_computed(
        values,
        "fee_cents",
        session_fee_cents(str(values["movement"]), int(values["boards_planned"])),
    )


def _check_entry(store: Store, values: Record) -> None:
    session = store.get("bridge_sessions", int(values["session_id"]))
    pair = store.get("bridge_pairs", int(values["pair_id"]))
    if not creating(values):
        return
    if session["status"] != "scheduled":
        raise ConflictError(f"session is {session['status']}; entries are closed")
    if pair["status"] != "active":
        raise ConflictError(f"pair is {pair['status']}")
    if store.count(
        "bridge_entries",
        {"session_id": session["id"], "pair_id": pair["id"], "status": ("entered", "checked_in")},
    ):
        raise ConflictError("pair is already entered in this session")
    entered = store.count(
        "bridge_entries",
        {
            "session_id": session["id"],
            "direction": values["direction"],
            "status": ("entered", "checked_in"),
        },
    )
    if entered >= int(session["tables_count"]):
        raise ConflictError(f"the {values['direction']} field is full")


def _check_deal(store: Store, values: Record) -> None:
    store.get("bridge_sessions", int(values["session_id"]))
    number = int(values["board_number"])
    if str(values["dealer"]) != dealer_for_board(number):
        raise ValidationError(f"board {number} is dealt by {dealer_for_board(number)}")
    if str(values["vulnerability"]) != vulnerability_for_board(number):
        raise ValidationError(f"board {number} vulnerability is {vulnerability_for_board(number)}")


def _check_result(store: Store, values: Record) -> None:
    deal = store.get("bridge_deals", int(values["deal_id"]))
    expected = score_for_ns(
        int(values["contract_level"]),
        str(values["strain"]),
        str(values["double_state"]),
        int(values["tricks_taken"]),
        str(values["declarer_side"]),
        str(deal["vulnerability"]),
    )
    require_computed(values, "score_ns", expected)
    if not creating(values):
        return
    if int(values["ns_pair_id"]) == int(values["ew_pair_id"]):
        raise ValidationError("a pair cannot play itself")
    if store.count(
        "bridge_results",
        {"deal_id": deal["id"], "ns_pair_id": values["ns_pair_id"], "status": "recorded"},
    ):
        raise ConflictError("this pair already has a result on the board")


def _check_deck_inspection(store: Store, values: Record) -> None:
    store.get("bridge_decks", int(values["deck_id"]))
    passed = int(values["marked_cards"]) == 0 and int(values["cards_counted"]) == 52
    require_computed(values, "passed", 1 if passed else 0)


# A table or deck out of service returns only through repair or
# quarantine; retirement is final from either resting state.
TABLE_TRANSITIONS = {
    "available": ("in_use", "under_repair", "retired"),
    "in_use": ("available", "under_repair"),
    "under_repair": ("available", "retired"),
}
MEMBER_TRANSITIONS = {"active": ("suspended", "left"), "suspended": ("active", "left")}

TABLE_SPEC = spec(
    "bridge_tables",
    code=text(max_length=20),
    name=text(max_length=60),
    status=status("available", TABLE_STATUSES),
    unique=("code",),
    transitions=TABLE_TRANSITIONS,
)
MEMBER_SPEC = spec(
    "bridge_members",
    name=text(),
    email=email("email"),
    grade=text(choices=GRADES),
    joined_at=stamp(),
    status=status("active", MEMBER_STATUSES),
    unique=("email",),
    transitions=MEMBER_TRANSITIONS,
)
PAIR_SPEC = spec(
    "bridge_pairs",
    code=text(max_length=20),
    first_member_id=ref(),
    second_member_id=ref(),
    status=status("active", PAIR_STATUSES),
    unique=("code",),
    transitions={"active": ("suspended", "dissolved"), "suspended": ("active", "dissolved")},
    validate=_check_pair,
)
SESSION_SPEC = spec(
    "bridge_sessions",
    title=text(max_length=80),
    movement=text(choices=MOVEMENTS),
    starts_at=stamp(),
    ends_at=stamp(),
    tables_count=count(minimum=1, maximum=40),
    boards_planned=count(minimum=1, maximum=36),
    fee_cents=money(),
    status=status("scheduled", SESSION_STATUSES),
    transitions={
        "scheduled": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    validate=_check_session,
)
ENTRY_SPEC = spec(
    "bridge_entries",
    session_id=ref(),
    pair_id=ref(),
    direction=text(choices=DIRECTIONS),
    table_number=count(minimum=1, maximum=40),
    status=status("entered", ENTRY_STATUSES),
    transitions={"entered": ("checked_in", "withdrawn"), "checked_in": ("withdrawn",)},
    validate=_check_entry,
)
DEAL_SPEC = spec(
    "bridge_deals",
    session_id=ref(),
    board_number=count(minimum=1, maximum=36),
    dealer=text(choices=DEALERS),
    vulnerability=text(choices=("none", "ns", "ew", "both")),
    status=status("unplayed", DEAL_STATUSES),
    transitions={"unplayed": ("in_play", "scored"), "in_play": ("scored",)},
    validate=_check_deal,
)
RESULT_SPEC = recorded_spec(
    "bridge_results",
    deal_id=ref(),
    ns_pair_id=ref(),
    ew_pair_id=ref(),
    contract_level=count(minimum=1, maximum=7),
    strain=text(choices=STRAINS),
    double_state=text(choices=DOUBLE_STATES),
    declarer_side=text(choices=("ns", "ew")),
    tricks_taken=count(minimum=0, maximum=13),
    score_ns=count(minimum=-10_000, maximum=10_000),
    validate=_check_result,
)
DECK_SPEC = spec(
    "bridge_decks",
    code=text(max_length=20),
    pattern=text(max_length=40),
    status=status("available", DECK_STATUSES),
    unique=("code",),
    transitions={
        "available": ("in_use", "quarantined", "retired"),
        "in_use": ("available", "quarantined"),
        "quarantined": ("available", "retired"),
    },
)
DECK_INSPECTION_SPEC = recorded_spec(
    "bridge_deck_inspections",
    deck_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    cards_counted=count(minimum=0, maximum=60),
    marked_cards=count(minimum=0, maximum=52),
    passed=count(minimum=0, maximum=1),
    validate=_check_deck_inspection,
)

SPECS = specs_of(
    TABLE_SPEC,
    MEMBER_SPEC,
    PAIR_SPEC,
    SESSION_SPEC,
    ENTRY_SPEC,
    DEAL_SPEC,
    RESULT_SPEC,
    DECK_SPEC,
    DECK_INSPECTION_SPEC,
)
