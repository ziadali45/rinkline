"""Service layer for weightlifting_club: transactional logic.

Classes, coefficients, progression, and specs live in
``weightlifting_club_domain``; this module keeps platforms,
lifters, bars, meets, entries, and attempts, closing an entry
in the transaction that records its sixth attempt.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.weightlifting_club_domain import (
    ATTEMPTS_PER_LIFT,
    BAR_KG,
    BAR_KINDS,
    CLASS_LABELS,
    LIFTS,
    MEET_STATUSES,
    MEMBER_KINDS,
    cancellation_refund_cents,
    entry_fee_cents,
    score_points,
    weight_class,
)


def add_platform(store: Store, code: str, name: str, boards_count: int) -> Record:
    """Register a lifting platform by its board count."""
    return store.add("wl_platforms", code=code, name=name, boards_count=boards_count)


def add_lifter(store: Store, code: str, name: str, email: str, bodyweight_grams: int) -> Record:
    """Register a lifter; the class follows the stated bodyweight."""
    return store.add(
        "wl_lifters",
        code=code,
        name=name,
        email=email,
        bodyweight_grams=bodyweight_grams,
        weight_class=weight_class(bodyweight_grams),
    )


def add_bar(store: Store, code: str, bar_kind: str) -> Record:
    """Register a bar at its kind's mass."""
    if bar_kind not in BAR_KINDS:
        raise ValidationError(f"bar_kind must be one of {', '.join(BAR_KINDS)}")
    return store.add("wl_bars", code=code, bar_kind=bar_kind, bar_kg=BAR_KG[bar_kind])


def schedule_meet(store: Store, code: str, name: str, platform_id: int, starts_at: str) -> Record:
    """Schedule a meet on an in-service platform."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        platform = store.get("wl_platforms", platform_id)
        if platform["status"] != "in_service":
            raise ConflictError(f"platform {platform['code']} is {platform['status']}")
        return store.add(
            "wl_meets", code=code, name=name, platform_id=platform_id, starts_at=starts_at
        )


def start_meet(store: Store, meet_id: int) -> Record:
    """Call the first lifter to the platform."""
    with store.transaction():
        meet = store.get("wl_meets", meet_id)
        if meet["status"] != "scheduled":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        return store.transition("wl_meets", meet_id, "lifting")


def enter_meet(store: Store, meet_id: int, lifter_id: int, member_kind: str) -> Record:
    """Enter a lifter in a meet at the exact entry fee."""
    with store.transaction():
        return store.add(
            "wl_entries",
            meet_id=meet_id,
            lifter_id=lifter_id,
            member_kind=member_kind,
            fee_cents=entry_fee_cents(member_kind),
        )


def _best_lift(store: Store, entry_id: int, lift: str) -> int:
    """Heaviest good attempt of one lift, zero when none stood."""
    good = store.list(
        "wl_attempts",
        where={"entry_id": entry_id, "lift": lift, "succeeded": 1, "status": "recorded"},
        order="weight_kg",
        descending=True,
        limit=1,
    )
    return int(good[0]["weight_kg"]) if good else 0


def record_attempt(
    store: Store,
    entry_id: int,
    lift: str,
    weight_kg: int,
    succeeded: int,
    lifted_at: str,
) -> Record:
    """Record one attempt; the sixth closes the entry.

    Attempts arrive in order per lift, the bar never goes down,
    and when both lifts are done the entry finishes with its
    total and coefficient score — or bombs out when either lift
    made no good attempt, scoring zero however strong the other.
    """
    parse_ts(lifted_at, "lifted_at")
    if lift not in LIFTS:
        raise ValidationError(f"lift must be one of {', '.join(LIFTS)}")
    with store.transaction():
        entry = store.get("wl_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        taken = store.count(
            "wl_attempts", {"entry_id": entry_id, "lift": lift, "status": "recorded"}
        )
        row = store.add(
            "wl_attempts",
            entry_id=entry_id,
            lift=lift,
            attempt_number=taken + 1,
            weight_kg=weight_kg,
            succeeded=succeeded,
            lifted_at=lifted_at,
        )
        snatch_taken = store.count(
            "wl_attempts", {"entry_id": entry_id, "lift": "snatch", "status": "recorded"}
        )
        jerk_taken = store.count(
            "wl_attempts", {"entry_id": entry_id, "lift": "clean_jerk", "status": "recorded"}
        )
        best_snatch = _best_lift(store, entry_id, "snatch")
        best_jerk = _best_lift(store, entry_id, "clean_jerk")
        closed = snatch_taken == ATTEMPTS_PER_LIFT and jerk_taken == ATTEMPTS_PER_LIFT
        total = best_snatch + best_jerk if best_snatch and best_jerk else 0
        if closed:
            entry = store.get("wl_entries", entry_id)
            lifter = store.get("wl_lifters", int(entry["lifter_id"]))
            points = score_points(total, str(lifter["weight_class"]))
            store.transition(
                "wl_entries",
                entry_id,
                "finished" if total else "bombed_out",
                {
                    "best_snatch_kg": best_snatch,
                    "best_clean_jerk_kg": best_jerk,
                    "total_kg": total,
                    "score_points": points,
                },
            )
        else:
            points = 0
            store.patch(
                "wl_entries",
                entry_id,
                best_snatch_kg=best_snatch,
                best_clean_jerk_kg=best_jerk,
            )
    row["best_snatch_kg"] = best_snatch
    row["best_clean_jerk_kg"] = best_jerk
    row["total_kg"] = total if closed else 0
    row["score_points"] = points
    row["entry_closed"] = 1 if closed else 0
    return row


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Pull a lifter from the meet, refunding by notice."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("wl_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        meet = store.get("wl_meets", int(entry["meet_id"]))
        refund = cancellation_refund_cents(
            int(entry["fee_cents"]), str(meet["starts_at"]), withdrawn_at
        )
        return store.transition("wl_entries", entry_id, "withdrawn", {"refund_cents": refund})


def finish_meet(store: Store, meet_id: int) -> Record:
    """Close a meet once every entry has finished or withdrawn."""
    with store.transaction():
        meet = store.get("wl_meets", meet_id)
        if meet["status"] != "lifting":
            raise ConflictError(f"meet #{meet_id} is {meet['status']}")
        open_entries = store.count("wl_entries", {"meet_id": meet_id, "status": "entered"})
        if open_entries:
            raise ConflictError(f"{open_entries} entries are still lifting")
        return store.transition("wl_meets", meet_id, "finished")


def lifter_position(store: Store, lifter_id: int) -> Record:
    """One lifter's entries, totals, and best score, in SQL."""
    lifter = store.get("wl_lifters", lifter_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("wl_entries", where={"lifter_id": lifter_id})
    )
    best_total = 0
    if entry_ids:
        ranked = store.list(
            "wl_entries",
            where={"id": entry_ids, "status": "finished"},
            order="total_kg",
            descending=True,
            limit=1,
        )
        best_total = int(ranked[0]["total_kg"]) if ranked else 0
    return {
        "lifter": lifter,
        "entries_finished": store.count(
            "wl_entries", {"lifter_id": lifter_id, "status": "finished"}
        ),
        "bomb_outs": store.count("wl_entries", {"lifter_id": lifter_id, "status": "bombed_out"}),
        "best_total_kg": best_total,
        "attempts": store.count("wl_attempts", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "good_attempts": store.count(
            "wl_attempts", {"entry_id": entry_ids, "succeeded": 1, "status": "recorded"}
        )
        if entry_ids
        else 0,
        "fees_cents": store.sum_field(
            "wl_entries",
            "fee_cents",
            {"lifter_id": lifter_id, "status": ("entered", "finished", "bombed_out")},
        ),
    }


def meet_position(store: Store, meet_id: int) -> Record:
    """One meet's entries, attempts, totals, and fees, in SQL."""
    meet = store.get("wl_meets", meet_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("wl_entries", where={"meet_id": meet_id})
    )
    return {
        "meet": meet,
        "entries": store.count("wl_entries", {"meet_id": meet_id}),
        "entries_finished": store.count("wl_entries", {"meet_id": meet_id, "status": "finished"}),
        "bomb_outs": store.count("wl_entries", {"meet_id": meet_id, "status": "bombed_out"}),
        "attempts": store.count("wl_attempts", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "totals_kg": store.sum_field(
            "wl_entries", "total_kg", {"meet_id": meet_id, "status": "finished"}
        ),
        "fees_cents": store.sum_field(
            "wl_entries",
            "fee_cents",
            {"meet_id": meet_id, "status": ("entered", "finished", "bombed_out")},
        ),
    }


def weightlifting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Platforms, lifters, meets, entries, and attempts in a window."""
    window = store.window(start, end)
    return {
        "platforms_in_service": store.count("wl_platforms", {"status": "in_service"}),
        "lifters_by_class": store.group_counts("wl_lifters", "weight_class", choices=CLASS_LABELS),
        "bars_by_kind": store.group_counts("wl_bars", "bar_kind", choices=BAR_KINDS),
        "meets": window.count("wl_meets", "starts_at"),
        "meets_by_status": store.group_counts("wl_meets", "status", choices=MEET_STATUSES),
        "entries_finished": store.count("wl_entries", {"status": "finished"}),
        "bomb_outs": store.count("wl_entries", {"status": "bombed_out"}),
        "attempts": window.count("wl_attempts", "lifted_at"),
        "good_attempts": window.count("wl_attempts", "lifted_at", succeeded=1),
        "fees_cents": store.sum_field(
            "wl_entries", "fee_cents", {"status": ("entered", "finished", "bombed_out")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
