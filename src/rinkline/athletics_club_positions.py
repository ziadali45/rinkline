"""Positions for athletics_club: standings and summaries.

Split from ``athletics_club_reports`` at the read seam so the
transactional services read apart from the bound SQL
aggregates; ``athletics_club_reports`` re-exports every name here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import athletics_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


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
