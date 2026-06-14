"""Meet-day services and reports for the athletics club.

Entries, start and result recording, qualifying positions,
and the summary live here; registering tracks, athletes,
and teams stays in services, which re-exports these names.
Wind legality is settled in the transaction that records
a result, never patched in afterwards.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import athletics_club_domain as domain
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


def athlete_position(store: Store, athlete_id: int) -> Record:
    """One athlete's entries, points, and disqualifications, in SQL."""
    athlete = store.get("ath_athletes", athlete_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("ath_entries", where={"athlete_id": athlete_id})
    )
    return {
        "athlete": athlete,
        "entries_finished": store.count(
            "ath_entries", {"athlete_id": athlete_id, "status": "finished"}
        ),
        "disqualifications": store.count(
            "ath_entries", {"athlete_id": athlete_id, "status": "disqualified"}
        ),
        "points": store.sum_field(
            "ath_entries", "points", {"athlete_id": athlete_id, "status": "finished"}
        ),
        "results": store.count("ath_results", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "wind_assisted": store.count(
            "ath_results", {"entry_id": entry_ids, "wind_legal": 0, "status": "recorded"}
        )
        if entry_ids
        else 0,
        "fees_cents": store.sum_field(
            "ath_entries",
            "fee_cents",
            {"athlete_id": athlete_id, "status": ("entered", "finished", "disqualified")},
        ),
    }


def meet_position(store: Store, meet_id: int) -> Record:
    """One meet's entries by event, points, and fees, in SQL."""
    meet = store.get("ath_meets", meet_id)
    return {
        "meet": meet,
        "entries_by_event": store.group_counts(
            "ath_entries", "event_kind", {"meet_id": meet_id}, choices=domain.EVENTS
        ),
        "entries_finished": store.count("ath_entries", {"meet_id": meet_id, "status": "finished"}),
        "disqualifications": store.count(
            "ath_entries", {"meet_id": meet_id, "status": "disqualified"}
        ),
        "points": store.sum_field(
            "ath_entries", "points", {"meet_id": meet_id, "status": "finished"}
        ),
        "fees_cents": store.sum_field(
            "ath_entries",
            "fee_cents",
            {"meet_id": meet_id, "status": ("entered", "finished", "disqualified")},
        ),
    }


def athletics_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tracks, athletes, meets, entries, and results in a window."""
    window = store.window(start, end)
    return {
        "tracks_in_service": store.count("ath_tracks", {"status": "in_service"}),
        "athletes_by_category": store.group_counts(
            "ath_athletes", "category", choices=domain.CATEGORIES
        ),
        "meets": window.count("ath_meets", "starts_at"),
        "entries_by_event": store.group_counts("ath_entries", "event_kind", choices=domain.EVENTS),
        "entries_finished": store.count("ath_entries", {"status": "finished"}),
        "disqualifications": store.count("ath_entries", {"status": "disqualified"}),
        "results": window.count("ath_results", "recorded_at"),
        "false_starts": store.count("ath_starts", {"false_start": 1, "status": "recorded"}),
        "points": store.sum_field("ath_entries", "points", {"status": "finished"}),
        "fees_cents": store.sum_field(
            "ath_entries",
            "fee_cents",
            {"status": ("entered", "finished", "disqualified")},
        ),
        "member_kinds": list(domain.MEMBER_KINDS),
    }


def qualifying_position(store: Store, meet_id: int, category: str) -> Record:
    """Qualifiers in one meet and category, counted in SQL.

    The points threshold is bound into the aggregate, so the
    summary never loads finished entries to compare in Python;
    the athlete set for the category is the bounded parent.
    """
    threshold = domain.qualifying_points(category)
    athlete_ids = tuple(
        int(row["id"]) for row in store.list("ath_athletes", where={"category": category})
    )
    qualifiers = (
        store.count_compared(
            "ath_entries",
            "points",
            ">=",
            threshold,
            where={
                "meet_id": meet_id,
                "athlete_id": athlete_ids,
                "status": "finished",
            },
        )
        if athlete_ids
        else 0
    )
    return {
        "meet_id": meet_id,
        "category": category,
        "qualifying_points": threshold,
        "athletes": len(athlete_ids),
        "qualifiers": qualifiers,
        "qualified": 1 if domain.has_qualified(category, threshold) else 0,
    }


def track_position(store: Store, track_id: int) -> Record:
    """One track's meets, entries, points, and fees, in SQL."""
    track = store.get("ath_tracks", track_id)
    meet_ids = tuple(
        int(row["id"]) for row in store.list("ath_meets", where={"track_id": track_id})
    )
    return {
        "track": track,
        "meets": store.count("ath_meets", {"track_id": track_id}),
        "entries_finished": store.count("ath_entries", {"meet_id": meet_ids, "status": "finished"})
        if meet_ids
        else 0,
        "points": store.sum_field(
            "ath_entries", "points", {"meet_id": meet_ids, "status": "finished"}
        )
        if meet_ids
        else 0,
        "fees_cents": store.sum_field(
            "ath_entries",
            "fee_cents",
            {"meet_id": meet_ids, "status": ("entered", "finished", "disqualified")},
        )
        if meet_ids
        else 0,
    }


def event_position(store: Store, event_kind: str) -> Record:
    """One event across meets: entries, points, and best mark.

    Aggregates are bound SQL over the event's entries; the
    best mark is the single ranked row in the direction the
    event rewards, loaded with a limit rather than a scan.
    """
    if event_kind not in domain.EVENTS:
        raise ValidationError(f"event_kind must be one of {', '.join(domain.EVENTS)}")
    where = {"event_kind": event_kind, "status": "finished"}
    ranked = store.list(
        "ath_entries",
        where=where,
        order="best_mark",
        descending=event_kind not in ("sprint_100", "sprint_200", "middle_800"),
        limit=1,
    )
    return {
        "event_kind": event_kind,
        "entries": store.count("ath_entries", {"event_kind": event_kind}),
        "entries_finished": store.count("ath_entries", where),
        "points": store.sum_field("ath_entries", "points", where),
        "best_mark": int(ranked[0]["best_mark"]) if ranked else 0,
        "disqualifications": store.count(
            "ath_entries", {"event_kind": event_kind, "status": "disqualified"}
        ),
    }
