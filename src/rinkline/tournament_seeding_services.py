"""Service layer for tournament_seeding: transactional logic over ``tournament_seeding_domain``.

Split from ``tournament_seeding`` (tournament seeding: ranking entrants into a fair bracket) so the
declarative and transactional half reads separately from the CLI
wiring; ``tournament_seeding`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.tournament_seeding_domain import BRACKET_SIZES as BRACKET_SIZES
from rinkline.tournament_seeding_domain import DISPUTE_SPEC as DISPUTE_SPEC
from rinkline.tournament_seeding_domain import DISPUTE_STATUSES as DISPUTE_STATUSES
from rinkline.tournament_seeding_domain import DIVISIONS as DIVISIONS
from rinkline.tournament_seeding_domain import ENTRANT_SPEC as ENTRANT_SPEC
from rinkline.tournament_seeding_domain import ENTRANT_STATUSES as ENTRANT_STATUSES
from rinkline.tournament_seeding_domain import MAX_POINTS as MAX_POINTS
from rinkline.tournament_seeding_domain import MEETING_SPEC as MEETING_SPEC
from rinkline.tournament_seeding_domain import POOL_SPEC as POOL_SPEC
from rinkline.tournament_seeding_domain import POOL_STATUSES as POOL_STATUSES
from rinkline.tournament_seeding_domain import SPECS as SPECS
from rinkline.tournament_seeding_domain import _check_entrant as _check_entrant
from rinkline.tournament_seeding_domain import _check_pool as _check_pool
from rinkline.tournament_seeding_domain import bracket_pairs as bracket_pairs
from rinkline.tournament_seeding_domain import bye_count as bye_count
from rinkline.tournament_seeding_domain import seed_order as seed_order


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
