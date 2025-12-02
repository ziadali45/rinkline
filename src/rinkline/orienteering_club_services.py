"""Service layer for the orienteering club: events and results.

Pace estimates, penalties, validators, and specs live in
``orienteering_club_domain``; results, splits, positions,
and the summary live in ``orienteering_club_reports``.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.orienteering_club_domain import (
    event_fee_cents,
    overtime_penalty,
    split_seconds,
)
from rinkline.orienteering_club_reports import course_position as course_position
from rinkline.orienteering_club_reports import entry_splits as entry_splits
from rinkline.orienteering_club_reports import event_results as event_results
from rinkline.orienteering_club_reports import events_due as events_due
from rinkline.orienteering_club_reports import inspect_kit as inspect_kit
from rinkline.orienteering_club_reports import member_position as member_position
from rinkline.orienteering_club_reports import orienteering_summary as orienteering_summary
from rinkline.orienteering_club_reports import quote_orienteering as quote_orienteering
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
