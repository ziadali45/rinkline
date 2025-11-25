"""Service layer for the orienteering club: events and results.

Pace estimates, penalties, validators, and specs live in
``orienteering_club_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.orienteering_club_domain import (
    BATTERY_PASS_BP,
    CLASS_CODES,
    ENTRY_STATUSES,
    EVENT_STATUSES,
    FORMATS,
    KIT_STATUSES,
    TERRAINS,
    climb_ratio_bp,
    estimated_seconds,
    event_fee_cents,
    overtime_penalty,
    split_seconds,
)
from rinkline.store import Record, Store


def schedule_event(
    store: Store,
    area_id: int,
    title: str,
    format_name: str,
    starts_at: str,
    ends_at: str,
    controls_planned: int,
    time_limit_minutes: int,
) -> Record:
    """Schedule an event; fee follows the format and controls."""
    fee = event_fee_cents(format_name, controls_planned)
    row = store.add(
        "orienteering_events",
        area_id=area_id,
        title=title,
        format=format_name,
        starts_at=starts_at,
        ends_at=ends_at,
        controls_planned=controls_planned,
        time_limit_minutes=time_limit_minutes,
        entry_fee_cents=fee,
    )
    return row


def enter_event(
    store: Store,
    event_id: int,
    member_id: int,
    course_id: int,
    start_at: str,
    dibber_number: int,
) -> Record:
    """Enter a member with a dibber and an allocated start time."""
    return store.add(
        "orienteering_entries",
        event_id=event_id,
        member_id=member_id,
        course_id=course_id,
        start_at=start_at,
        dibber_number=dibber_number,
    )


def withdraw_entry(store: Store, entry_id: int) -> Record:
    """Withdraw an entry before its start."""
    return store.transition("orienteering_entries", entry_id, "withdrawn")


def start_event(store: Store, event_id: int) -> Record:
    """Start an event once its courses have their controls placed."""
    event = store.get_in("orienteering_events", event_id, ("scheduled",), "event")
    courses = store.list("orienteering_courses", where={"area_id": int(event["area_id"])})
    placed = sum(
        store.count("orienteering_controls", {"course_id": int(course["id"])}) for course in courses
    )
    if placed < int(event["controls_planned"]):
        raise ConflictError(
            f"only {placed} of {event['controls_planned']} planned controls are placed"
        )
    row = store.transition("orienteering_events", event_id, "in_progress")
    row["controls_placed"] = placed
    return row


def complete_event(store: Store, event_id: int) -> Record:
    """Complete an event once no entry is still out on a course."""
    store.get_in("orienteering_events", event_id, ("in_progress",), "event")
    out = store.count(
        "orienteering_entries", {"event_id": event_id, "status": ("entered", "started")}
    )
    if out:
        raise ConflictError(f"{out} entries are still out")
    return store.transition("orienteering_events", event_id, "completed")


def cancel_event(store: Store, event_id: int) -> Record:
    """Cancel an event that will not be run."""
    return store.transition("orienteering_events", event_id, "cancelled")


def start_entry(store: Store, entry_id: int) -> Record:
    """Start an entered competitor at their allocated time."""
    entry = store.get_in("orienteering_entries", entry_id, ("entered",), "entry")
    event = store.get("orienteering_events", int(entry["event_id"]))
    if event["status"] != "in_progress":
        raise ConflictError(f"event is {event['status']}; starts need it in progress")
    return store.transition("orienteering_entries", entry_id, "started")


def record_punch(store: Store, entry_id: int, control_id: int, punched_at: str) -> Record:
    """Punch a control; the split from the last punch is derived."""
    entry = store.get("orienteering_entries", entry_id)
    punches = store.list(
        "orienteering_punches",
        where={"entry_id": entry_id, "status": "recorded"},
        order="punched_at",
    )
    previous_at = str(punches[-1]["punched_at"]) if punches else str(entry["start_at"])
    split = split_seconds(previous_at, punched_at)
    row = store.add(
        "orienteering_punches",
        entry_id=entry_id,
        control_id=control_id,
        punched_at=punched_at,
        split_seconds=split,
    )
    row["controls_punched"] = len(punches) + 1
    return row


def finish_entry(store: Store, entry_id: int, finish_at: str) -> Record:
    """Finish a competitor; missed controls mean did-not-finish.

    Classic, sprint, and night entries must punch every control
    on their course in order. Score entries bank control points
    minus the overtime penalty, and always finish.
    """
    entry = store.get_in("orienteering_entries", entry_id, ("started",), "entry")
    event = store.get("orienteering_events", int(entry["event_id"]))
    course = store.get("orienteering_courses", int(entry["course_id"]))
    elapsed = int(
        minutes_between(parse_ts(str(entry["start_at"])), parse_ts(finish_at, "finish_at")) * 60
    )
    if elapsed <= 0:
        raise ValidationError("finish_at must sit after the start time")
    punches = store.list("orienteering_punches", where={"entry_id": entry_id, "status": "recorded"})
    if event["format"] == "score":
        points = sum(
            int(store.get("orienteering_controls", int(row["control_id"]))["points"])
            for row in punches
        )
        penalty = overtime_penalty(elapsed, int(event["time_limit_minutes"]))
        score = max(0, points - penalty)
        target = "finished"
    else:
        score = 0
        penalty = 0
        target = "finished" if len(punches) >= int(course["controls_count"]) else "dnf"
    with store.transaction():
        store.patch(
            "orienteering_entries",
            entry_id,
            finish_at=finish_at,
            elapsed_seconds=elapsed,
            score_points=score,
        )
        row = store.transition("orienteering_entries", entry_id, target)
    row["elapsed_seconds"] = elapsed
    row["score_points"] = score
    row["overtime_penalty"] = penalty
    row["controls_punched"] = len(punches)
    return row


def inspect_kit(
    store: Store,
    kit_id: int,
    checked_at: str,
    checker_name: str,
    battery_bp: int,
    signal_ok: bool,
) -> Record:
    """Check a timing kit; flat or silent units quarantine."""
    passed = battery_bp >= BATTERY_PASS_BP and signal_ok
    kit = store.get("orienteering_kits", kit_id)
    with store.transaction():
        row = store.add(
            "orienteering_kit_inspections",
            kit_id=kit_id,
            checked_at=checked_at,
            checker_name=checker_name,
            battery_bp=battery_bp,
            signal_ok=signal_ok,
            passed=1 if passed else 0,
        )
        if not passed and kit["status"] in ("available", "in_use"):
            store.transition("orienteering_kits", kit_id, "quarantined")
        if passed and kit["status"] == "quarantined":
            store.transition("orienteering_kits", kit_id, "available")
    row["kit_status"] = store.get("orienteering_kits", kit_id)["status"]
    return row


def events_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled events starting inside a stated horizon."""
    rows = store.list_due(
        "orienteering_events", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["area_code"] = store.get("orienteering_areas", int(row["area_id"]))["code"]
        row["entries"] = store.count(
            "orienteering_entries",
            {"event_id": int(row["id"]), "status": ("entered", "started")},
        )
    return rows


def event_results(store: Store, event_id: int) -> list[Record]:
    """Results ranking: score descends, elapsed ascends, dnf last."""
    event = store.get("orienteering_events", event_id)
    entries = store.list(
        "orienteering_entries",
        where={"event_id": event_id, "status": ("finished", "dnf")},
    )
    table: list[Record] = []
    for entry in entries:
        table.append(
            {
                "entry_id": entry["id"],
                "member_name": store.get("orienteering_members", int(entry["member_id"]))["name"],
                "class_code": store.get("orienteering_members", int(entry["member_id"]))[
                    "class_code"
                ],
                "course_id": entry["course_id"],
                "status": entry["status"],
                "elapsed_seconds": entry["elapsed_seconds"],
                "score_points": entry["score_points"],
                "controls_punched": store.count(
                    "orienteering_punches",
                    {"entry_id": int(entry["id"]), "status": "recorded"},
                ),
            }
        )
    if event["format"] == "score":
        table.sort(
            key=lambda row: (
                row["status"] != "finished",
                -int(row["score_points"]),
                int(row["elapsed_seconds"] or 0),
            )
        )
    else:
        table.sort(
            key=lambda row: (
                row["status"] != "finished",
                int(row["elapsed_seconds"] or 0),
                str(row["member_name"]),
            )
        )
    for rank, row in enumerate(table, start=1):
        row["rank"] = rank
    return table


def entry_splits(store: Store, entry_id: int) -> list[Record]:
    """Leg splits for one entry with time lost to the fastest leg.

    The fastest split on each leg across the whole event is the
    benchmark; time lost is stated per leg, never hidden inside
    a total nobody can interrogate after the event.
    """
    store.get("orienteering_entries", entry_id)  # must exist
    punches = store.list(
        "orienteering_punches",
        where={"entry_id": entry_id, "status": "recorded"},
        order="punched_at",
    )
    rows: list[Record] = []
    for punch in punches:
        control = store.get("orienteering_controls", int(punch["control_id"]))
        rivals = store.list(
            "orienteering_punches",
            where={"control_id": int(control["id"]), "status": "recorded"},
        )
        fastest = min(int(row["split_seconds"]) for row in rivals)
        rows.append(
            {
                "control_number": control["control_number"],
                "code": control["code"],
                "split_seconds": punch["split_seconds"],
                "fastest_seconds": fastest,
                "time_lost_seconds": int(punch["split_seconds"]) - fastest,
            }
        )
    return rows


def member_position(store: Store, member_id: int) -> Record:
    """Events, finishes, and best elapsed for one member."""
    member = store.get("orienteering_members", member_id)
    entries = store.list("orienteering_entries", where={"member_id": member_id})
    finished = [row for row in entries if row["status"] == "finished"]
    return {
        "member_id": member_id,
        "name": member["name"],
        "class_code": member["class_code"],
        "status": member["status"],
        "events_entered": len(entries),
        "finishes": len(finished),
        "dnf": sum(1 for row in entries if row["status"] == "dnf"),
        "best_elapsed_seconds": min(
            (int(row["elapsed_seconds"]) for row in finished if row["elapsed_seconds"]),
            default=None,
        ),
        "score_points": sum(int(row["score_points"]) for row in finished),
    }


def course_position(store: Store, course_id: int) -> Record:
    """Length, climb, estimate, and controls placed for a course."""
    course = store.get("orienteering_courses", course_id)
    return {
        "course_id": course_id,
        "name": course["name"],
        "class_code": course["class_code"],
        "length_m": course["length_m"],
        "climb_m": course["climb_m"],
        "climb_ratio_bp": climb_ratio_bp(int(course["length_m"]), int(course["climb_m"])),
        "estimated_seconds": estimated_seconds(
            int(course["length_m"]), int(course["climb_m"]), str(course["class_code"])
        ),
        "controls_count": course["controls_count"],
        "controls_placed": store.count("orienteering_controls", {"course_id": course_id}),
        "entries": store.count("orienteering_entries", {"course_id": course_id}),
    }


def orienteering_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Areas, events, entries, punches, and kits in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("areas_by_terrain", "orienteering_areas", "terrain", TERRAINS),
                ("members_by_class", "orienteering_members", "class_code", CLASS_CODES),
                ("events_by_format", "orienteering_events", "format", FORMATS),
                ("events_by_status", "orienteering_events", "status", EVENT_STATUSES),
                ("entries_by_status", "orienteering_entries", "status", ENTRY_STATUSES),
                ("kits_by_status", "orienteering_kits", "status", KIT_STATUSES),
            )
        ),
        "events": window.count("orienteering_events", "starts_at"),
        "punches": window.count("orienteering_punches", "punched_at", status="recorded"),
    }


def quote_orienteering(
    length_m: int, climb_m: int, class_code: str, format_name: str, controls_planned: int
) -> Record:
    """Estimated winning time and entry fee for a stated course."""
    return {
        "estimated_seconds": estimated_seconds(length_m, climb_m, class_code),
        "climb_ratio_bp": climb_ratio_bp(length_m, climb_m),
        "entry_fee_cents": event_fee_cents(format_name, controls_planned),
        "overtime_penalty_example": overtime_penalty(3_900, 60),
    }
