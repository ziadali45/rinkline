"""Orienteering club: pace estimates, punches, splits, results."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import orienteering_club as orienteering
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _area(store: Store) -> Record:
    return store.create(
        "orienteering_areas",
        {
            "code": "WOOD-1",
            "name": "Mill Wood",
            "terrain": "forest",
            "map_scale": 10_000,
        },
    )


def _member(store: Store, name: str, email: str) -> Record:
    return store.create(
        "orienteering_members",
        {
            "name": name,
            "class_code": "M21",
            "email": email,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def _course(store: Store, area_id: int, controls: int = 3) -> Record:
    course = store.create(
        "orienteering_courses",
        {
            "area_id": area_id,
            "name": "Brown course",
            "class_code": "M21",
            "length_m": 8_000,
            "climb_m": 200,
            "controls_count": controls,
        },
    )
    for number in range(1, controls + 1):
        store.create(
            "orienteering_controls",
            {
                "course_id": int(course["id"]),
                "control_number": number,
                "code": 30 + number,
                "feature": f"re-entrant {number}",
                "points": 10 * number,
            },
        )
    return course


def _controls(store: Store, course_id: int) -> list[Record]:
    return store.list(
        "orienteering_controls", where={"course_id": course_id}, order="control_number"
    )


def _event(store: Store, area_id: int, fmt: str = "classic") -> Record:
    return orienteering.schedule_event(
        store,
        area_id,
        "Winter classic",
        fmt,
        "2027-01-10T09:00:00Z",
        "2027-01-10T13:00:00Z",
        3,
        120,
    )


def test_pace_penalty_and_fee_arithmetic_exact() -> None:
    assert orienteering.effective_metres(8_000, 200) == 10_000
    assert orienteering.estimated_seconds(8_000, 200, "M21") == 3_000
    assert orienteering.estimated_seconds(8_000, 200, "W50") == 4_200
    assert orienteering.climb_ratio_bp(8_000, 200) == 250
    assert orienteering.overtime_penalty(3_600, 60) == 0
    assert orienteering.overtime_penalty(3_601, 60) == 10
    assert orienteering.overtime_penalty(3_900, 60) == 50
    assert orienteering.event_fee_cents("night", 25) == 1_150
    assert orienteering.event_fee_cents("sprint", 12) == 700
    assert orienteering.split_seconds("2027-01-10T10:00:00Z", "2027-01-10T10:05:00Z") == 300
    quote = orienteering.quote_orienteering(8_000, 200, "M21", "classic", 20)
    assert quote["estimated_seconds"] == 3_000
    assert quote["entry_fee_cents"] == 900
    with pytest.raises(ValidationError, match="class_code must"):
        orienteering.estimated_seconds(8_000, 200, "M99")


def test_classic_event_run_and_ranked(store: Store) -> None:
    area = _area(store)
    course = _course(store, int(area["id"]))
    controls = _controls(store, int(course["id"]))
    event = _event(store, int(area["id"]))
    assert event["entry_fee_cents"] == 900
    runners = []
    for index, (name, start) in enumerate(
        (
            ("Runner Ann", "2027-01-10T10:00:00Z"),
            ("Runner Bob", "2027-01-10T10:01:00Z"),
            ("Runner Cat", "2027-01-10T10:02:00Z"),
        )
    ):
        member = _member(store, name, f"runner{index}@example.org")
        entry = orienteering.enter_event(
            store, int(event["id"]), int(member["id"]), int(course["id"]), start, 100 + index
        )
        runners.append(entry)
    with pytest.raises(ConflictError, match="60 seconds apart"):
        late = _member(store, "Runner Dan", "dan@example.org")
        orienteering.enter_event(
            store,
            int(event["id"]),
            int(late["id"]),
            int(course["id"]),
            "2027-01-10T10:00:30Z",
            200,
        )
    started = orienteering.start_event(store, int(event["id"]))
    assert started["controls_placed"] == 3
    plans = (
        ("10:05", "10:12", "10:20", "10:25"),
        ("10:07", "10:13", "10:22", "10:28"),
        ("10:06", "10:14", None, "10:30"),
    )
    finishes = []
    for entry, plan in zip(runners, plans, strict=True):
        orienteering.start_entry(store, int(entry["id"]))
        for control, at in zip(controls, plan[:3], strict=True):
            if at is not None:
                orienteering.record_punch(
                    store, int(entry["id"]), int(control["id"]), f"2027-01-10T{at}:00Z"
                )
        finishes.append(
            orienteering.finish_entry(store, int(entry["id"]), f"2027-01-10T{plan[3]}:00Z")
        )
    assert finishes[0]["elapsed_seconds"] == 1_500
    assert finishes[0]["status"] == "finished"
    assert finishes[2]["status"] == "dnf"
    assert finishes[2]["controls_punched"] == 2
    results = orienteering.event_results(store, int(event["id"]))
    assert [(row["member_name"], row["rank"]) for row in results] == [
        ("Runner Ann", 1),
        ("Runner Bob", 2),
        ("Runner Cat", 3),
    ]
    splits = orienteering.entry_splits(store, int(runners[0]["id"]))
    assert [row["split_seconds"] for row in splits] == [300, 420, 480]
    assert [row["time_lost_seconds"] for row in splits] == [60, 60, 0]
    completed = orienteering.complete_event(store, int(event["id"]))
    assert completed["status"] == "completed"
    position = orienteering.course_position(store, int(course["id"]))
    assert position["estimated_seconds"] == 3_000
    assert position["controls_placed"] == 3


def test_punch_order_and_dibber_refusals(store: Store) -> None:
    area = _area(store)
    course = _course(store, int(area["id"]))
    controls = _controls(store, int(course["id"]))
    event = _event(store, int(area["id"]))
    ann = _member(store, "Runner Ann", "ann@example.org")
    bob = _member(store, "Runner Bob", "bob@example.org")
    entry = orienteering.enter_event(
        store, int(event["id"]), int(ann["id"]), int(course["id"]), "2027-01-10T10:00:00Z", 101
    )
    with pytest.raises(ConflictError, match="dibber 101 is already issued"):
        orienteering.enter_event(
            store,
            int(event["id"]),
            int(bob["id"]),
            int(course["id"]),
            "2027-01-10T10:05:00Z",
            101,
        )
    orienteering.start_event(store, int(event["id"]))
    orienteering.start_entry(store, int(entry["id"]))
    with pytest.raises(ValidationError, match="next control is 1"):
        orienteering.record_punch(
            store, int(entry["id"]), int(controls[1]["id"]), "2027-01-10T10:05:00Z"
        )
    orienteering.record_punch(
        store, int(entry["id"]), int(controls[0]["id"]), "2027-01-10T10:05:00Z"
    )
    with pytest.raises(ConflictError, match="already punched"):
        orienteering.record_punch(
            store, int(entry["id"]), int(controls[0]["id"]), "2027-01-10T10:06:00Z"
        )


def test_score_event_points_and_overtime(store: Store) -> None:
    area = _area(store)
    course = _course(store, int(area["id"]))
    controls = _controls(store, int(course["id"]))
    event = orienteering.schedule_event(
        store,
        int(area["id"]),
        "Score night",
        "score",
        "2027-01-10T18:00:00Z",
        "2027-01-10T21:00:00Z",
        3,
        60,
    )
    ann = _member(store, "Runner Ann", "ann@example.org")
    entry = orienteering.enter_event(
        store, int(event["id"]), int(ann["id"]), int(course["id"]), "2027-01-10T19:00:00Z", 101
    )
    orienteering.start_event(store, int(event["id"]))
    orienteering.start_entry(store, int(entry["id"]))
    # Any order banks points in a score event: 30 + 10 = 40.
    orienteering.record_punch(
        store, int(entry["id"]), int(controls[2]["id"]), "2027-01-10T19:20:00Z"
    )
    orienteering.record_punch(
        store, int(entry["id"]), int(controls[0]["id"]), "2027-01-10T19:40:00Z"
    )
    finished = orienteering.finish_entry(store, int(entry["id"]), "2027-01-10T20:05:00Z")
    assert finished["elapsed_seconds"] == 3_900
    assert finished["overtime_penalty"] == 50
    assert finished["score_points"] == 0
    assert finished["status"] == "finished"


def test_kit_inspection_quarantine(store: Store) -> None:
    kit = store.create("orienteering_kits", {"code": "KIT-1", "kind": "control_unit"})
    failed = orienteering.inspect_kit(
        store, int(kit["id"]), "2027-01-09T09:00:00Z", "Checker Cal", 2_000, True
    )
    assert (failed["passed"], failed["kit_status"]) == (0, "quarantined")
    passed = orienteering.inspect_kit(
        store, int(kit["id"]), "2027-01-09T10:00:00Z", "Checker Cal", 8_000, True
    )
    assert (passed["passed"], passed["kit_status"]) == (1, "available")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    area = _area(store)
    event = _event(store, int(area["id"]))
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "orienteering catalogue")
    require_permission(viewer, "orienteering quote")
    require_permission(operator, "orienteering punch")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "orienteering punch")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "orienteering members")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "orienteering results")
    require_permission(ctx_factory("manager").actor, "orienteering results")
    summary = orienteering.orienteering_summary(store, JAN, MAR)
    assert summary["areas_by_terrain"]["forest"] == 1
    assert summary["events"] == 1
    due = orienteering.events_due(store, JAN, 90)
    assert [row["id"] for row in due] == [event["id"]]
    quote = orienteering.orienteering_quote(
        ctx_factory("viewer"),
        {
            "length_m": "8000",
            "climb_m": "200",
            "class_code": "M21",
            "format_name": "classic",
            "controls_planned": "20",
        },
    )
    assert quote["estimated_seconds"] == 3_000
    areas = orienteering.orienteering_areas(ctx_factory("manager"), {"terrain": "forest"})
    assert len(areas) == 1
