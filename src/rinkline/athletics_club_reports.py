"""Meet-day services and reports for the athletics club.

Entries, start and result recording, qualifying positions,
and the summary live here; registering tracks, athletes,
and teams stays in services, which re-exports these names.
Wind legality is settled in the transaction that records
a result, never patched in afterwards.
"""

from __future__ import annotations

from rinkline import athletics_club_domain as domain
from rinkline.athletics_club_positions import athlete_position as athlete_position
from rinkline.athletics_club_positions import athletics_summary as athletics_summary
from rinkline.athletics_club_positions import event_position as event_position
from rinkline.athletics_club_positions import meet_position as meet_position
from rinkline.athletics_club_positions import qualifying_position as qualifying_position
from rinkline.athletics_club_positions import track_position as track_position
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def schedule_meet(store: Store, code: str, name: str, track_id: int, starts_at: str) -> Record:
    """Schedule a meet on an in-service track."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        track = store.get("ath_tracks", track_id)
        if track["status"] != "in_service":
            raise ConflictError(f"track {track['code']} is {track['status']}")
        return store.add("ath_meets", code=code, name=name, track_id=track_id, starts_at=starts_at)


def start_meet(store: Store, meet_id: int) -> Record:
    """Call the first event."""
    with store.transaction():
        meet = store.get("ath_meets", meet_id)
        if meet["status"] != "scheduled":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        return store.transition("ath_meets", meet_id, "competing")


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Pull an athlete from an event, refunding by notice."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("ath_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        meet = store.get("ath_meets", int(entry["meet_id"]))
        refund = domain.cancellation_refund_cents(
            int(entry["fee_cents"]), str(meet["starts_at"]), withdrawn_at
        )
        return store.transition("ath_entries", entry_id, "withdrawn", {"refund_cents": refund})


def finish_meet(store: Store, meet_id: int) -> Record:
    """Close a meet once every entry is settled."""
    with store.transaction():
        meet = store.get("ath_meets", meet_id)
        if meet["status"] != "competing":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        open_entries = store.count("ath_entries", {"meet_id": meet_id, "status": "entered"})
        if open_entries:
            raise ConflictError(f"{open_entries} entries are still competing")
        return store.transition("ath_meets", meet_id, "finished")


def enter_event(
    store: Store, meet_id: int, athlete_id: int, event_kind: str, member_kind: str
) -> Record:
    """Enter an athlete in one event at the exact fee."""
    if event_kind not in domain.EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(domain.EVENTS)}")
    with store.transaction():
        return store.add(
            "ath_entries",
            meet_id=meet_id,
            athlete_id=athlete_id,
            event_kind=event_kind,
            member_kind=member_kind,
            fee_cents=domain.entry_fee_cents(member_kind),
        )


def record_start(store: Store, entry_id: int, reaction_ms: int, started_at: str) -> Record:
    """Record a reaction time; anticipation disqualifies at once.

    One false start ends the entry in the same transaction, so
    a disqualified sprinter can never be given a result later
    by a desk that missed the starter's call.
    """
    parse_ts(started_at, "started_at")
    false_start = domain.is_false_start(reaction_ms)
    with store.transaction():
        row = store.add(
            "ath_starts",
            entry_id=entry_id,
            started_at=started_at,
            reaction_ms=reaction_ms,
            false_start=1 if false_start else 0,
        )
        if false_start:
            store.transition("ath_entries", entry_id, "disqualified")
    row["entry_disqualified"] = 1 if false_start else 0
    return row


def record_result(
    store: Store, entry_id: int, mark: int, wind_tenths: int, recorded_at: str
) -> Record:
    """Record a mark; the last allowed attempt closes the entry.

    Points and wind legality are computed here and re-derived
    by the validator; the entry's best mark only ever moves in
    the direction its event rewards.
    """
    parse_ts(recorded_at, "recorded_at")
    with store.transaction():
        entry = store.get("ath_entries", entry_id)
        event_kind = str(entry["event_kind"])
        taken = store.count("ath_results", {"entry_id": entry_id, "status": "recorded"})
        row = store.add(
            "ath_results",
            entry_id=entry_id,
            attempt_number=taken + 1,
            recorded_at=recorded_at,
            mark=mark,
            wind_tenths=wind_tenths,
            wind_legal=1 if domain.wind_legal(event_kind, wind_tenths) else 0,
            points=domain.event_points(event_kind, mark),
        )
        best = domain.better_mark(event_kind, int(entry["best_mark"]), mark)
        closed = taken + 1 == domain.attempts_allowed(event_kind)
        changes = {"best_mark": best, "points": domain.event_points(event_kind, best)}
        if closed:
            store.transition("ath_entries", entry_id, "finished", changes)
        else:
            store.patch("ath_entries", entry_id, **changes)
    row["best_mark"] = best
    row["entry_points"] = changes["points"]
    row["entry_closed"] = 1 if closed else 0
    return row
