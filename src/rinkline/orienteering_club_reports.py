"""Reports and late services for the orienteering club.

Kit inspection, due lists, results, splits, positions,
and the summary, split from event running.
"""

from __future__ import annotations

from datetime import datetime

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
)
from rinkline.store import Record, Store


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
