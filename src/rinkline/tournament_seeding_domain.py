"""Tournament seeding domain: brackets, byes, and pool specs.

Bracket sizes, bye counts, seed order, pool/entrant validators,
and specs, split from recording meetings and disputes.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import specs_of

BRACKET_SIZES = (4, 8, 16, 32, 64)
DIVISIONS = ("youth", "adult", "veteran", "mixed", "open")
MAX_POINTS = 100_000
POOL_STATUSES = ("open", "locked", "drawn", "complete")
ENTRANT_STATUSES = ("entered", "seeded", "reserve", "withdrawn", "walkover")
DISPUTE_STATUSES = ("open", "upheld", "rejected", "too_late")


def bye_count(bracket_size: int, entrants: int) -> int:
    """Byes the top seeds take when the bracket is not full."""
    if bracket_size not in BRACKET_SIZES:
        raise ValidationError(f"bracket_size must be one of {BRACKET_SIZES}")
    if not 0 <= entrants <= bracket_size:
        raise ValidationError("entrants cannot pass the bracket size")
    return bracket_size - entrants


def bracket_pairs(bracket_size: int) -> tuple[tuple[int, int], ...]:
    """First-round seed pairings in the standard fold order.

    The fold keeps the top seeds apart as long as possible:
    one meets the last seed, two the second last, and the
    order of pairs puts the one-seed's half first.
    """
    if bracket_size not in BRACKET_SIZES:
        raise ValidationError(f"bracket_size must be one of {BRACKET_SIZES}")
    pairs = [(seed, bracket_size + 1 - seed) for seed in range(1, bracket_size // 2 + 1)]
    return tuple(pairs)


def seed_order(entrants: list[Record], head_to_head: dict[tuple[int, int], int]) -> list[int]:
    """Entrant ids in seed order: points, head-to-head, entry stamp.

    ``head_to_head`` maps a pair of entrant ids to the winner's
    id where they met this season; it only breaks exact points
    ties, so a single upset cannot leapfrog a season of points.
    """
    ranked = sorted(
        entrants,
        key=lambda row: (-int(row["points"]), str(row["entered_at"]), int(row["id"])),
    )
    changed = True
    while changed:
        changed = False
        for index in range(len(ranked) - 1):
            upper, lower = ranked[index], ranked[index + 1]
            if int(upper["points"]) != int(lower["points"]):
                continue
            winner = head_to_head.get((int(upper["id"]), int(lower["id"])))
            if winner == int(lower["id"]):
                ranked[index], ranked[index + 1] = lower, upper
                changed = True
    return [int(row["id"]) for row in ranked]


def _check_pool(_store: Store, values: Record) -> None:
    if int(values["bracket_size"]) not in BRACKET_SIZES:
        raise ValidationError(f"bracket_size must be one of {BRACKET_SIZES}")
    parse_ts(str(values["entries_close_at"]), "entries_close_at")


def _check_entrant(store: Store, values: Record) -> None:
    pool = store.get("seeding_pools", int(values["pool_id"]))
    entered = parse_ts(str(values["entered_at"]), "entered_at")
    if pool["status"] == "open" and entered > parse_ts(
        str(pool["entries_close_at"]), "entries_close_at"
    ):
        raise ValidationError("entries closed before this entrant arrived")
    for other in store.list("seeding_entrants", where={"pool_id": pool["id"]}):
        same = str(other["entrant_name"]).lower() == str(values["entrant_name"]).lower()
        if same and other["id"] != values.get("id") and other["status"] != "withdrawn":
            raise ConflictError(f"{values['entrant_name']!r} is already entered in this pool")


POOL_SPEC = spec(
    "seeding_pools",
    tournament_name=text(max_length=100),
    division=text(choices=DIVISIONS),
    bracket_size=count(minimum=4, maximum=64),
    entries_close_at=stamp(),
    first_match_at=stamp(required=False),
    status=status("open", POOL_STATUSES),
    transitions={"open": ("locked",), "locked": ("drawn",), "drawn": ("complete",)},
    validate=_check_pool,
)
ENTRANT_SPEC = spec(
    "seeding_entrants",
    pool_id=ref(),
    entrant_name=text(max_length=80),
    points=count(maximum=MAX_POINTS, default=0),
    seed=count(maximum=64, default=0),
    entered_at=stamp(),
    status=status("entered", ENTRANT_STATUSES),
    transitions={
        "entered": ("seeded", "reserve", "withdrawn"),
        "seeded": ("withdrawn", "walkover"),
        "reserve": ("seeded", "withdrawn"),
    },
    validate=_check_entrant,
)
MEETING_SPEC = spec(
    "seeding_meetings",
    pool_id=ref(),
    winner_id=ref(),
    loser_id=ref(),
    met_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)
DISPUTE_SPEC = spec(
    "seeding_disputes",
    entrant_id=ref(),
    lodged_at=stamp(),
    reason=text(max_length=300),
    corrected_points=count(maximum=MAX_POINTS, required=False),
    status=status("open", DISPUTE_STATUSES),
    transitions={"open": ("upheld", "rejected", "too_late")},
)
SPECS = specs_of(POOL_SPEC, ENTRANT_SPEC, MEETING_SPEC, DISPUTE_SPEC)
