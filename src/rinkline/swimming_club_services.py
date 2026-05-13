"""Service layer for swimming_club: transactional domain logic.

Seeding, splits, points, and specs live in
``swimming_club_domain``; this module keeps pools, swimmers,
galas, entries, and results, seeding heats from entry times and
closing entries in the transaction that records their result.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.swimming_club_domain import (
    GALA_STATUSES,
    MEMBER_KINDS,
    STROKES,
    cancellation_refund_cents,
    entry_fee_cents,
    place_points,
    qualifying_cs,
    seed_lane,
    splits_total_cs,
)


def add_pool(store: Store, code: str, name: str, length_m: int, lanes: int) -> Record:
    """Register a pool by length and lane count."""
    return store.add("swim_pools", code=code, name=name, length_m=length_m, lanes=lanes)


def add_swimmer(store: Store, code: str, name: str, email: str, squad: str) -> Record:
    """Register a swimmer in a squad."""
    return store.add("swim_swimmers", code=code, name=name, email=email, squad=squad)


def schedule_gala(store: Store, code: str, name: str, pool_id: int, starts_at: str) -> Record:
    """Schedule a gala at an in-service pool."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        pool = store.get("swim_pools", pool_id)
        if pool["status"] != "in_service":
            raise ConflictError(f"pool {pool['code']} is {pool['status']}")
        return store.add("swim_galas", code=code, name=name, pool_id=pool_id, starts_at=starts_at)


def start_gala(store: Store, gala_id: int) -> Record:
    """Call the first heat to the blocks."""
    with store.transaction():
        gala = store.get("swim_galas", gala_id)
        if gala["status"] != "scheduled":
            raise ConflictError(f"gala #{gala_id} is {gala['status']}")
        return store.transition("swim_galas", gala_id, "racing")


def enter_event(
    store: Store,
    gala_id: int,
    swimmer_id: int,
    stroke: str,
    distance_m: int,
    member_kind: str,
    entry_time_cs: int,
) -> Record:
    """Enter a swimmer in one event at the exact entry fee.

    The entry time seeds the heats; zero means no time, and a
    no-time entry seeds behind every timed swimmer.
    """
    if stroke not in STROKES:
        raise ValidationError(f"stroke must be one of {', '.join(STROKES)}")
    with store.transaction():
        return store.add(
            "swim_entries",
            gala_id=gala_id,
            swimmer_id=swimmer_id,
            stroke=stroke,
            distance_m=distance_m,
            member_kind=member_kind,
            entry_time_cs=entry_time_cs,
            fee_cents=entry_fee_cents(distance_m, member_kind),
        )


def seed_event(store: Store, gala_id: int, stroke: str, distance_m: int) -> Record:
    """Seed one event's heats from entry times, fastest last heat.

    Entries sort by entry time with no-time entries behind the
    timed field; heats fill from the slowest, so the fastest
    heat races last, and lanes fan out from the middle.
    """
    if stroke not in STROKES:
        raise ValidationError(f"stroke must be one of {', '.join(STROKES)}")
    with store.transaction():
        gala = store.get("swim_galas", gala_id)
        pool = store.get("swim_pools", int(gala["pool_id"]))
        lanes = int(pool["lanes"])
        entries = store.list(
            "swim_entries",
            where={
                "gala_id": gala_id,
                "stroke": stroke,
                "distance_m": distance_m,
                "status": "entered",
            },
        )
        if not entries:
            raise ConflictError("no entered swimmers to seed in this event")
        # Timed entries first by time, then no-time entries by id,
        # so seeding is stable however the entries arrived.
        ranked = sorted(
            entries,
            key=lambda row: (
                int(row["entry_time_cs"]) == 0,
                int(row["entry_time_cs"]),
                int(row["id"]),
            ),
        )
        heats = (len(ranked) + lanes - 1) // lanes
        seeded = []
        for index, entry in enumerate(ranked):
            heat = heats - index // lanes
            rank_in_heat = index % lanes + 1
            lane = seed_lane(rank_in_heat, lanes)
            store.patch("swim_entries", int(entry["id"]), heat_number=heat, lane=lane)
            seeded.append({"entry_id": int(entry["id"]), "heat_number": heat, "lane": lane})
    return {"gala_id": gala_id, "stroke": stroke, "distance_m": distance_m, "seeded": seeded}


def record_result(
    store: Store,
    entry_id: int,
    place: int,
    splits_cs: str,
    disqualified: int,
    dq_reason: str,
    raced_at: str,
) -> Record:
    """Record a result; the entry closes with it.

    Splits arrive comma-joined in centiseconds and the total is
    their exact sum. A disqualified swim scores no points and
    must carry its reason; a clean swim's points follow the
    place table, computed here rather than typed.
    """
    parse_ts(raced_at, "raced_at")
    splits = tuple(int(part) for part in splits_cs.split(",") if part.strip())
    with store.transaction():
        entry = store.get("swim_entries", entry_id)
        total = splits_total_cs(splits) if splits else 0
        row = store.add(
            "swim_results",
            entry_id=entry_id,
            place=place,
            splits_cs=",".join(str(split) for split in splits),
            total_cs=total,
            points=0 if disqualified else place_points(place),
            disqualified=disqualified,
            dq_reason=dq_reason,
            raced_at=raced_at,
        )
        store.transition("swim_entries", entry_id, "finished")
        standard = qualifying_cs(str(entry["stroke"]), int(entry["distance_m"]))
    row["qualifying_cs"] = standard
    row["qualified"] = 1 if not disqualified and total and total <= standard else 0
    row["entry_time_cs"] = int(entry["entry_time_cs"])
    row["improvement_cs"] = int(entry["entry_time_cs"]) - total if total else 0
    return row


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Scratch an entry before the gala, refunding by notice."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("swim_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        gala = store.get("swim_galas", int(entry["gala_id"]))
        refund = cancellation_refund_cents(
            int(entry["fee_cents"]), str(gala["starts_at"]), withdrawn_at
        )
        return store.transition("swim_entries", entry_id, "withdrawn", {"refund_cents": refund})


def finish_gala(store: Store, gala_id: int) -> Record:
    """Close a gala once every entry has raced or withdrawn."""
    with store.transaction():
        gala = store.get("swim_galas", gala_id)
        if gala["status"] != "racing":
            raise ConflictError(f"gala #{gala_id} is {gala['status']}")
        open_entries = store.count("swim_entries", {"gala_id": gala_id, "status": "entered"})
        if open_entries:
            raise ConflictError(f"{open_entries} entries have not raced")
        return store.transition("swim_galas", gala_id, "finished")


def _entry_points(store: Store, entry_ids: tuple[int, ...]) -> int:
    """Place points across a set of entries, zero when none."""
    if not entry_ids:
        return 0
    return store.sum_field("swim_results", "points", {"entry_id": entry_ids, "status": "recorded"})


def swimmer_position(store: Store, swimmer_id: int) -> Record:
    """One swimmer's entries, points, and disqualifications, in SQL."""
    swimmer = store.get("swim_swimmers", swimmer_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("swim_entries", where={"swimmer_id": swimmer_id})
    )
    return {
        "swimmer": swimmer,
        "entries_finished": store.count(
            "swim_entries", {"swimmer_id": swimmer_id, "status": "finished"}
        ),
        "wins": store.count(
            "swim_results",
            {"entry_id": entry_ids, "place": 1, "disqualified": 0, "status": "recorded"},
        )
        if entry_ids
        else 0,
        "points": _entry_points(store, entry_ids),
        "disqualifications": store.count(
            "swim_results", {"entry_id": entry_ids, "disqualified": 1, "status": "recorded"}
        )
        if entry_ids
        else 0,
        "fees_cents": store.sum_field(
            "swim_entries",
            "fee_cents",
            {"swimmer_id": swimmer_id, "status": ("entered", "finished")},
        ),
    }


def gala_position(store: Store, gala_id: int) -> Record:
    """One gala's entries, results, points, and fees, in SQL."""
    gala = store.get("swim_galas", gala_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("swim_entries", where={"gala_id": gala_id})
    )
    return {
        "gala": gala,
        "entries": store.count("swim_entries", {"gala_id": gala_id}),
        "entries_finished": store.count("swim_entries", {"gala_id": gala_id, "status": "finished"}),
        "results": store.count("swim_results", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "points": _entry_points(store, entry_ids),
        "fees_cents": store.sum_field(
            "swim_entries",
            "fee_cents",
            {"gala_id": gala_id, "status": ("entered", "finished")},
        ),
    }


def swimming_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pools, swimmers, galas, entries, and results in a window."""
    window = store.window(start, end)
    return {
        "pools_in_service": store.count("swim_pools", {"status": "in_service"}),
        "entries_by_stroke": store.group_counts("swim_entries", "stroke", choices=STROKES),
        "galas": window.count("swim_galas", "starts_at"),
        "galas_by_status": store.group_counts("swim_galas", "status", choices=GALA_STATUSES),
        "entries_finished": store.count("swim_entries", {"status": "finished"}),
        "results": window.count("swim_results", "raced_at"),
        "disqualifications": window.count("swim_results", "raced_at", disqualified=1),
        "points": store.sum_field("swim_results", "points", {"status": "recorded"}),
        "fees_cents": store.sum_field(
            "swim_entries", "fee_cents", {"status": ("entered", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
