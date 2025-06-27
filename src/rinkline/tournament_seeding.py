"""Tournament seeding: ranking entrants into a fair bracket.

Rules unique to this slice:
- A seeding pool belongs to one tournament name and one division,
  with a bracket size that must be a power of two between four
  and sixty-four, because a bracket that is not is a spreadsheet
  argument waiting for the first round.
- Entrants carry ranking points from the season in whole points.
  Seeds are computed from points, then head-to-head wins between
  tied entrants, then the earlier entry stamp, so the order is
  deterministic and reproducible from the rows alone; nobody
  seeds by reputation in the bar afterwards.
- The bracket pairs highest against lowest in the standard fold:
  seed one meets the last seed, seed two the second last, and
  when entrants fall short of the bracket size the top seeds
  take the byes, counted exactly, never handed out by favour.
- A pool locks once the draw is published. Late entrants after
  the lock join a reserve list in entry order and may replace a
  withdrawal before the first match, inheriting the withdrawn
  seed so the published bracket does not reshuffle.
- Withdrawal after the first match is a walkover, not a reseeding:
  the opponent advances and the seed stays empty in the record,
  because rewriting history mid-tournament helps nobody.
- Points disputes are lodged against an entrant with a reason
  and resolved by correcting the points before the lock; after
  the lock a dispute can only be recorded, not acted on, and the
  summary says how many arrived too late.
- Entrant names are programme information: the pool, seeds, and
  bracket stay viewer-safe; disputes and the summary, which name
  who argued about points, need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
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


def enter_pool(
    store: Store, pool_id: int, entrant_name: str, points: int, entered_at: str
) -> Record:
    """Enter an entrant, or reserve-list them once the pool locks."""
    pool = store.get_in("seeding_pools", pool_id, ("open", "locked"), "seeding pool")
    row = store.add(
        "seeding_entrants",
        pool_id=pool_id,
        entrant_name=entrant_name,
        points=points,
        entered_at=entered_at,
    )
    if pool["status"] == "locked":
        row = store.transition("seeding_entrants", int(row["id"]), "reserve")
    return row


def record_meeting(
    store: Store, pool_id: int, winner_id: int, loser_id: int, met_at: str
) -> Record:
    """Record a season meeting used only to break points ties."""
    if winner_id == loser_id:
        raise ValidationError("an entrant cannot meet themselves")
    for entrant_id in (winner_id, loser_id):
        entrant = store.get("seeding_entrants", entrant_id)
        if int(entrant["pool_id"]) != pool_id:
            raise ValidationError(f"entrant #{entrant_id} is not in pool #{pool_id}")
    return store.add(
        "seeding_meetings",
        pool_id=pool_id,
        winner_id=winner_id,
        loser_id=loser_id,
        met_at=met_at,
    )


def lock_pool(store: Store, pool_id: int, at: str) -> Record:
    """Lock entries and assign seeds in computed order."""
    pool = store.get_in("seeding_pools", pool_id, ("open",), "seeding pool")
    if parse_ts(at, "at") < parse_ts(str(pool["entries_close_at"]), "entries_close_at"):
        raise ConflictError(f"entries run until {pool['entries_close_at']}")
    entrants = [
        row
        for row in store.list("seeding_entrants", where={"pool_id": pool_id})
        if row["status"] == "entered"
    ]
    if len(entrants) < 2:
        raise ConflictError("a bracket needs at least two entrants")
    if len(entrants) > int(pool["bracket_size"]):
        raise ConflictError(
            f"{len(entrants)} entrants pass the {pool['bracket_size']} bracket; "
            "trim the pool before locking"
        )
    meetings: dict[tuple[int, int], int] = {}
    for row in store.list("seeding_meetings", where={"pool_id": pool_id, "status": "recorded"}):
        meetings[(int(row["winner_id"]), int(row["loser_id"]))] = int(row["winner_id"])
        meetings[(int(row["loser_id"]), int(row["winner_id"]))] = int(row["winner_id"])
    for seed, entrant_id in enumerate(seed_order(entrants, meetings), start=1):
        store.transition("seeding_entrants", entrant_id, "seeded", {"seed": seed})
    return store.transition("seeding_pools", pool_id, "locked")


def draw_bracket(store: Store, pool_id: int) -> Record:
    """Publish the draw: pairs by seed, byes to the top seeds."""
    pool = store.get_in("seeding_pools", pool_id, ("locked",), "seeding pool")
    seeded = {
        int(row["seed"]): row
        for row in store.list("seeding_entrants", where={"pool_id": pool_id, "status": "seeded"})
    }
    size = int(pool["bracket_size"])
    byes = bye_count(size, len(seeded))
    pairs = []
    for upper, lower in bracket_pairs(size):
        pairs.append(
            {
                "upper_seed": upper,
                "upper": seeded[upper]["entrant_name"] if upper in seeded else None,
                "lower_seed": lower,
                "lower": seeded[lower]["entrant_name"] if lower in seeded else None,
                "bye": lower not in seeded,
            }
        )
    store.transition("seeding_pools", pool_id, "drawn")
    return {"pool_id": pool_id, "bracket_size": size, "byes": byes, "pairs": pairs}


def replace_withdrawal(store: Store, entrant_id: int, at: str) -> Record:
    """A reserve inherits a withdrawn seed before the first match."""
    entrant = store.get_in("seeding_entrants", entrant_id, ("seeded",), "entrant")
    pool = store.get("seeding_pools", int(entrant["pool_id"]))
    if pool["first_match_at"] and parse_ts(at, "at") >= parse_ts(
        str(pool["first_match_at"]), "first_match_at"
    ):
        return store.transition("seeding_entrants", entrant_id, "walkover")
    reserves = [
        row
        for row in store.list(
            "seeding_entrants",
            where={"pool_id": pool["id"], "status": "reserve"},
            order="entered_at",
        )
    ]
    store.transition("seeding_entrants", entrant_id, "withdrawn")
    if not reserves:
        return {"withdrawn": entrant["entrant_name"], "replacement": None}
    replacement = store.transition(
        "seeding_entrants", int(reserves[0]["id"]), "seeded", {"seed": entrant["seed"]}
    )
    return {"withdrawn": entrant["entrant_name"], "replacement": replacement["entrant_name"]}


def lodge_dispute(
    store: Store, entrant_id: int, lodged_at: str, reason: str, corrected_points: int
) -> Record:
    """Dispute an entrant's points; after the lock it is record only."""
    entrant = store.get("seeding_entrants", entrant_id)
    pool = store.get("seeding_pools", int(entrant["pool_id"]))
    if len(reason.strip()) < 10:
        raise ValidationError("dispute reason needs at least 10 characters")
    row = store.add(
        "seeding_disputes",
        entrant_id=entrant_id,
        lodged_at=lodged_at,
        reason=reason,
        corrected_points=corrected_points,
    )
    if pool["status"] != "open":
        row = store.transition("seeding_disputes", int(row["id"]), "too_late")
    return row


def resolve_dispute(store: Store, dispute_id: int, upheld: bool) -> Record:
    """Uphold a points correction before the lock, or reject it."""
    dispute = store.get_in("seeding_disputes", dispute_id, ("open",), "dispute")
    if upheld:
        store.patch(
            "seeding_entrants",
            int(dispute["entrant_id"]),
            points=int(dispute["corrected_points"] or 0),
        )
        return store.transition("seeding_disputes", dispute_id, "upheld")
    return store.transition("seeding_disputes", dispute_id, "rejected")


def seeding_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pools, entrants, byes, and disputes over a window."""
    w = store.window(start, end)
    pools = w.rows("seeding_pools", "entries_close_at")
    return {
        "pools": len(pools),
        "pools_by_status": w.groups("seeding_pools", "status", POOL_STATUSES),
        "entrants": w.count("seeding_entrants", "entered_at"),
        "reserves": store.count("seeding_entrants", {"status": "reserve"}),
        "withdrawals": store.count("seeding_entrants", {"status": "withdrawn"}),
        "walkovers": store.count("seeding_entrants", {"status": "walkover"}),
        "disputes_open": store.count("seeding_disputes", {"status": "open"}),
        "disputes_too_late": store.count("seeding_disputes", {"status": "too_late"}),
        "meetings": w.count("seeding_meetings", "met_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    bracket_sizes=BRACKET_SIZES, divisions=DIVISIONS, max_points=MAX_POINTS
)
list_pools = commands.lister("seeding_pools", order="entries_close_at", filters=("status",))
create = commands.creator(
    "seeding_pools", ("tournament_name", "division", "bracket_size", "entries_close_at")
)
enter = commands.delegate(enter_pool, "pool_id:int", "entrant_name", "points:int", "entered_at")
list_entrants = commands.lister(
    "seeding_entrants", order="seed", filters=("status",), int_filters=("pool_id",)
)
meeting = commands.delegate(
    record_meeting, "pool_id:int", "winner_id:int", "loser_id:int", "met_at"
)
lock = commands.delegate(lock_pool, "id:int", "at")
draw = commands.delegate(draw_bracket, "id:int")
withdraw = commands.delegate(replace_withdrawal, "id:int", "at")
dispute = commands.delegate(
    lodge_dispute, "entrant_id:int", "lodged_at", "reason", "corrected_points:int"
)
list_disputes = commands.lister("seeding_disputes", order="lodged_at", filters=("status",))
resolve = commands.delegate(resolve_dispute, "id:int", "upheld:flag")
complete = commands.transitioner("seeding_pools", "complete")
summary = commands.delegate(seeding_summary, "window")

COMMANDS = commands.registry(
    "seeding",
    ("catalogue", "Bracket sizes and divisions.", catalogue),
    ("pools", "Seeding pools.", list_pools),
    ("create", "Open a seeding pool (manager).", create),
    ("enter", "Enter an entrant with season points.", enter),
    ("entrants", "Entrants and seeds.", list_entrants),
    ("meeting", "Record a head-to-head meeting.", meeting),
    ("lock", "Lock entries and assign seeds (manager).", lock),
    ("draw", "Publish the bracket draw (manager).", draw),
    ("withdraw", "Withdraw; a reserve inherits the seed.", withdraw),
    ("dispute", "Dispute an entrant's points.", dispute),
    ("disputes", "Points disputes (manager).", list_disputes),
    ("resolve-dispute", "Resolve a points dispute (manager).", resolve),
    ("complete", "Complete a drawn pool (manager).", complete),
    ("summary", "Seeding summary (manager).", summary),
)
