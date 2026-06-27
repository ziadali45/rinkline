"""Meet-day services and reports for the gymnastics club.

Entries, routine recording, apparatus positions, and the
window summary live here; registering apparatus, gymnasts,
and teams stays in services, which re-exports these names.
The fourth apparatus closes an entry in the transaction
that records it, so an all-around total is never half-written.
"""

from __future__ import annotations

from rinkline import gymnastics_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.gymnastics_club_positions import apparatus_position as apparatus_position
from rinkline.gymnastics_club_positions import entry_position as entry_position
from rinkline.gymnastics_club_positions import gymnast_position as gymnast_position
from rinkline.gymnastics_club_positions import gymnastics_summary as gymnastics_summary
from rinkline.gymnastics_club_positions import medal_table as medal_table
from rinkline.gymnastics_club_positions import meet_position as meet_position
from rinkline.gymnastics_club_positions import team_position as team_position
from rinkline.store import Record, Store


def schedule_meet(store: Store, code: str, name: str, starts_at: str) -> Record:
    """Schedule a meet, but only with a full set of apparatus up.

    An all-around meet needs every apparatus in service; finding
    the beam sidelined on the morning is exactly what the check
    at scheduling time exists to prevent.
    """
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        for kind in domain.APPARATUS:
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


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Pull a gymnast from the meet, refunding by notice."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("gym_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        meet = store.get("gym_meets", int(entry["meet_id"]))
        refund = domain.cancellation_refund_cents(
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
            fee_cents=domain.entry_fee_cents(member_kind),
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
    if apparatus not in domain.APPARATUS:
        raise ValidationError(f"apparatus must be one of {', '.join(domain.APPARATUS)}")
    score = domain.routine_score_hundredths(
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
        closed = len(recorded) == len(domain.APPARATUS)
        total = (
            domain.all_around_hundredths(tuple(int(item["score_hundredths"]) for item in recorded))
            if closed
            else 0
        )
        if closed:
            store.transition("gym_entries", entry_id, "finished", {"total_hundredths": total})
    row["routines_recorded"] = len(recorded)
    row["entry_closed"] = 1 if closed else 0
    row["total_hundredths"] = total
    return row
