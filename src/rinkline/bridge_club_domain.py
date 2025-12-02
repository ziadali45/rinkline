"""Domain layer for the bridge club: duplicate scoring and deals.

Split from ``bridge_club_services`` so validators and specs
read separately from the transactional services; contract
scoring, the vulnerability cycle, matchpoints, and IMPs live
in ``bridge_club_scoring``, re-exported here. Scores are
whole points, fees integer cents, percentages basis points.
"""

from __future__ import annotations

from rinkline.bridge_club_scoring import DEALERS as DEALERS
from rinkline.bridge_club_scoring import DIRECTIONS as DIRECTIONS
from rinkline.bridge_club_scoring import DOUBLE_STATES as DOUBLE_STATES
from rinkline.bridge_club_scoring import FEE_CENTS as FEE_CENTS
from rinkline.bridge_club_scoring import IMP_BOUNDS as IMP_BOUNDS
from rinkline.bridge_club_scoring import MOVEMENTS as MOVEMENTS
from rinkline.bridge_club_scoring import STRAINS as STRAINS
from rinkline.bridge_club_scoring import VULNERABILITY_CYCLE as VULNERABILITY_CYCLE
from rinkline.bridge_club_scoring import _trick_value as _trick_value
from rinkline.bridge_club_scoring import _undertrick_penalty as _undertrick_penalty
from rinkline.bridge_club_scoring import contract_score as contract_score
from rinkline.bridge_club_scoring import dealer_for_board as dealer_for_board
from rinkline.bridge_club_scoring import imps_for_difference as imps_for_difference
from rinkline.bridge_club_scoring import matchpoints_x2 as matchpoints_x2
from rinkline.bridge_club_scoring import percentage_bp as percentage_bp
from rinkline.bridge_club_scoring import score_for_ns as score_for_ns
from rinkline.bridge_club_scoring import session_fee_cents as session_fee_cents
from rinkline.bridge_club_scoring import vulnerability_for_board as vulnerability_for_board
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of

GRADES = ("master", "expert", "club", "novice")
TABLE_STATUSES = ("available", "in_use", "under_repair", "retired")
MEMBER_STATUSES = ("active", "suspended", "left")
PAIR_STATUSES = ("active", "suspended", "dissolved")
SESSION_STATUSES = ("scheduled", "in_progress", "completed", "cancelled")
ENTRY_STATUSES = ("entered", "checked_in", "withdrawn")
DEAL_STATUSES = ("unplayed", "in_play", "scored")
DECK_STATUSES = ("available", "in_use", "quarantined", "retired")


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
