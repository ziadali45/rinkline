"""Service layer for gymnastics_club: transactional logic.

Caps, scoring, and specs live in ``gymnastics_club_domain``; this
module keeps apparatus, gymnasts, teams, meets, entries, and
routines, closing an entry in the transaction that records its
fourth apparatus so the all-around total is never half-written.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.gymnastics_club_domain import (
    APPARATUS,
    LEVELS,
    MEET_STATUSES,
    MEMBER_KINDS,
    TEAM_COUNTING_ENTRIES,
    all_around_hundredths,
    cancellation_refund_cents,
    entry_fee_cents,
    medal_band,
    routine_score_hundredths,
    team_total_hundredths,
)
from rinkline.store import Record, Store


def add_apparatus(
    store: Store, code: str, name: str, apparatus_kind: str, mat_thickness_mm: int
) -> Record:
    """Register one piece of apparatus with its landing mat."""
    if apparatus_kind not in APPARATUS:
        raise ValidationError(f"apparatus_kind must be one of {', '.join(APPARATUS)}")
    return store.add(
        "gym_apparatus",
        code=code,
        name=name,
        apparatus_kind=apparatus_kind,
        mat_thickness_mm=mat_thickness_mm,
    )


def add_gymnast(store: Store, code: str, name: str, email: str, level: str) -> Record:
    """Register a gymnast at a stated competition level."""
    if level not in LEVELS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    return store.add("gym_gymnasts", code=code, name=name, email=email, level=level)


def add_team(store: Store, code: str, name: str, level: str) -> Record:
    """Register a team; its gymnasts must match this level."""
    if level not in LEVELS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    return store.add("gym_teams", code=code, name=name, level=level)


def schedule_meet(store: Store, code: str, name: str, starts_at: str) -> Record:
    """Schedule a meet, but only with a full set of apparatus up.

    An all-around meet needs every apparatus in service; finding
    the beam sidelined on the morning is exactly what the check
    at scheduling time exists to prevent.
    """
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        for kind in APPARATUS:
            ready = store.count("gym_apparatus", {"apparatus_kind": kind, "status": "in_service"})
            if not ready:
                raise ConflictError(f"no {kind} apparatus is in service")
        return store.add("gym_meets", code=code, name=name, starts_at=starts_at)


def start_meet(store: Store, meet_id: int) -> Record:
    """Open the competition floor."""
    with store.transaction():
        meet = store.get("gym_meets", meet_id)
        if meet["status"] != "scheduled":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        return store.transition("gym_meets", meet_id, "competing")


def enter_meet(
    store: Store, meet_id: int, gymnast_id: int, team_id: int, member_kind: str
) -> Record:
    """Enter a gymnast for a team at the exact entry fee."""
    with store.transaction():
        return store.add(
            "gym_entries",
            meet_id=meet_id,
            gymnast_id=gymnast_id,
            team_id=team_id,
            member_kind=member_kind,
            fee_cents=entry_fee_cents(member_kind),
        )


def record_routine(
    store: Store,
    entry_id: int,
    apparatus: str,
    difficulty_hundredths: int,
    execution_hundredths: int,
    penalty_hundredths: int,
    performed_at: str,
) -> Record:
    """Record one routine; the fourth closes the all-around entry.

    The score is computed here and re-derived by the validator
    inside the same transaction, so a stored routine can never
    disagree with its own difficulty, execution, and penalty.
    """
    parse_ts(performed_at, "performed_at")
    if apparatus not in APPARATUS:
        raise ValidationError(f"apparatus must be one of {', '.join(APPARATUS)}")
    score = routine_score_hundredths(
        difficulty_hundredths, execution_hundredths, penalty_hundredths
    )
    with store.transaction():
        row = store.add(
            "gym_routines",
            entry_id=entry_id,
            apparatus=apparatus,
            performed_at=performed_at,
            difficulty_hundredths=difficulty_hundredths,
            execution_hundredths=execution_hundredths,
            penalty_hundredths=penalty_hundredths,
            score_hundredths=score,
        )
        recorded = store.list(
            "gym_routines", where={"entry_id": entry_id, "status": "recorded"}, order="id"
        )
        closed = len(recorded) == len(APPARATUS)
        total = (
            all_around_hundredths(tuple(int(item["score_hundredths"]) for item in recorded))
            if closed
            else 0
        )
        if closed:
            store.transition("gym_entries", entry_id, "finished", {"total_hundredths": total})
    row["routines_recorded"] = len(recorded)
    row["entry_closed"] = 1 if closed else 0
    row["total_hundredths"] = total
    return row


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Pull a gymnast from the meet, refunding by notice."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("gym_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        meet = store.get("gym_meets", int(entry["meet_id"]))
        refund = cancellation_refund_cents(
            int(entry["fee_cents"]), str(meet["starts_at"]), withdrawn_at
        )
        return store.transition("gym_entries", entry_id, "withdrawn", {"refund_cents": refund})


def finish_meet(store: Store, meet_id: int) -> Record:
    """Close a meet once no entry is still competing."""
    with store.transaction():
        meet = store.get("gym_meets", meet_id)
        if meet["status"] != "competing":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        open_entries = store.count("gym_entries", {"meet_id": meet_id, "status": "entered"})
        if open_entries:
            raise ConflictError(f"{open_entries} entries have not finished")
        return store.transition("gym_meets", meet_id, "finished")


def gymnast_position(store: Store, gymnast_id: int) -> Record:
    """One gymnast's entries, best total, and fees, in SQL."""
    gymnast = store.get("gym_gymnasts", gymnast_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("gym_entries", where={"gymnast_id": gymnast_id})
    )
    best_total = 0
    if entry_ids:
        ranked = store.list(
            "gym_entries",
            where={"id": entry_ids, "status": "finished"},
            order="total_hundredths",
            descending=True,
            limit=1,
        )
        best_total = int(ranked[0]["total_hundredths"]) if ranked else 0
    return {
        "gymnast": gymnast,
        "entries_finished": store.count(
            "gym_entries", {"gymnast_id": gymnast_id, "status": "finished"}
        ),
        "best_total_hundredths": best_total,
        "routines": store.count("gym_routines", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "routine_points_hundredths": store.sum_field(
            "gym_routines", "score_hundredths", {"entry_id": entry_ids, "status": "recorded"}
        )
        if entry_ids
        else 0,
        "fees_cents": store.sum_field(
            "gym_entries",
            "fee_cents",
            {"gymnast_id": gymnast_id, "status": ("entered", "finished")},
        ),
    }


def team_position(store: Store, meet_id: int, team_id: int) -> Record:
    """A team's counting total in one meet, best entries in SQL.

    Only the counting entries are loaded, ordered by total in
    the database; the rest of the register stays where it is.
    """
    team = store.get("gym_teams", team_id)
    counting = store.list(
        "gym_entries",
        where={"meet_id": meet_id, "team_id": team_id, "status": "finished"},
        order="total_hundredths",
        descending=True,
        limit=TEAM_COUNTING_ENTRIES,
    )
    totals = tuple(int(row["total_hundredths"]) for row in counting)
    return {
        "team": team,
        "meet_id": meet_id,
        "entries_finished": store.count(
            "gym_entries", {"meet_id": meet_id, "team_id": team_id, "status": "finished"}
        ),
        "counting_totals_hundredths": list(totals),
        "team_total_hundredths": team_total_hundredths(totals),
    }


def meet_position(store: Store, meet_id: int) -> Record:
    """One meet's entries, routines, totals, and fees, in SQL."""
    meet = store.get("gym_meets", meet_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("gym_entries", where={"meet_id": meet_id})
    )
    return {
        "meet": meet,
        "entries": store.count("gym_entries", {"meet_id": meet_id}),
        "entries_finished": store.count("gym_entries", {"meet_id": meet_id, "status": "finished"}),
        "routines": store.count("gym_routines", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "totals_hundredths": store.sum_field(
            "gym_entries", "total_hundredths", {"meet_id": meet_id, "status": "finished"}
        ),
        "fees_cents": store.sum_field(
            "gym_entries",
            "fee_cents",
            {"meet_id": meet_id, "status": ("entered", "finished")},
        ),
    }


def gymnastics_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Apparatus, gymnasts, meets, entries, and routines in a window."""
    window = store.window(start, end)
    return {
        "apparatus_by_kind": store.group_counts(
            "gym_apparatus", "apparatus_kind", choices=APPARATUS
        ),
        "gymnasts_by_level": store.group_counts("gym_gymnasts", "level", choices=LEVELS),
        "meets": window.count("gym_meets", "starts_at"),
        "meets_by_status": store.group_counts("gym_meets", "status", choices=MEET_STATUSES),
        "entries_finished": store.count("gym_entries", {"status": "finished"}),
        "routines": window.count("gym_routines", "performed_at"),
        "routine_points_hundredths": store.sum_field(
            "gym_routines", "score_hundredths", {"status": "recorded"}
        ),
        "fees_cents": store.sum_field(
            "gym_entries", "fee_cents", {"status": ("entered", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }


def apparatus_position(store: Store, apparatus: str) -> Record:
    """One apparatus: routines, points, average, and best, in SQL."""
    if apparatus not in APPARATUS:
        raise ValidationError(f"apparatus must be one of {', '.join(APPARATUS)}")
    where = {"apparatus": apparatus, "status": "recorded"}
    routines = store.count("gym_routines", where)
    points = store.sum_field("gym_routines", "score_hundredths", where)
    ranked = store.list(
        "gym_routines", where=where, order="score_hundredths", descending=True, limit=1
    )
    return {
        "apparatus": apparatus,
        "apparatus_in_service": store.count(
            "gym_apparatus", {"apparatus_kind": apparatus, "status": "in_service"}
        ),
        "routines": routines,
        "points_hundredths": points,
        "average_hundredths": points // routines if routines else 0,
        "best_hundredths": int(ranked[0]["score_hundredths"]) if ranked else 0,
    }


def medal_table(store: Store, meet_id: int) -> Record:
    """Finished entries ranked by total, medal band by level.

    Only the top ten finished entries are loaded, ordered in
    SQL; each band is derived from the gymnast's registered
    level rather than stored where it could drift.
    """
    meet = store.get("gym_meets", meet_id)
    ranked = store.list(
        "gym_entries",
        where={"meet_id": meet_id, "status": "finished"},
        order="total_hundredths",
        descending=True,
        limit=10,
    )
    rows: list[Record] = []
    for place, entry in enumerate(ranked, start=1):
        gymnast = store.get("gym_gymnasts", int(entry["gymnast_id"]))
        rows.append(
            {
                "place": place,
                "gymnast_code": gymnast["code"],
                "level": gymnast["level"],
                "total_hundredths": int(entry["total_hundredths"]),
                "medal": medal_band(str(gymnast["level"]), int(entry["total_hundredths"])),
            }
        )
    return {"meet": meet, "medal_table": rows}


def entry_position(store: Store, entry_id: int) -> Record:
    """One entry: routines done, apparatus left, and running total.

    The remaining apparatus are the declared four minus the
    recorded set, so a desk can call the next rotation without
    loading the whole routines register.
    """
    entry = store.get("gym_entries", entry_id)
    recorded = store.list(
        "gym_routines", where={"entry_id": entry_id, "status": "recorded"}, order="id"
    )
    done = [str(row["apparatus"]) for row in recorded]
    return {
        "entry": entry,
        "routines_recorded": len(recorded),
        "apparatus_done": done,
        "apparatus_remaining": [kind for kind in APPARATUS if kind not in done],
        "running_total_hundredths": store.sum_field(
            "gym_routines",
            "score_hundredths",
            {"entry_id": entry_id, "status": "recorded"},
        ),
        "penalties_hundredths": store.sum_field(
            "gym_routines",
            "penalty_hundredths",
            {"entry_id": entry_id, "status": "recorded"},
        ),
    }
