"""Sailing club: handicaps, rig inspections, race results."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import sailing_club as sailing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _boat(store: Store, code: str = "DING-1", boat_class: str = "dinghy") -> Record:
    return store.create(
        "sailing_boats",
        {
            "code": code,
            "name": f"Boat {code}",
            "boat_class": boat_class,
            "sail_area_m2_x10": 120,
        },
    )


def _member(store: Store, level: str = "competent", email: str = "sam@example.org") -> Record:
    return store.create(
        "sailing_members",
        {
            "name": "Sailor Sam",
            "email": email,
            "level": level,
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )


def test_handicap_speed_points_and_fee_arithmetic_exact() -> None:
    assert sailing.corrected_seconds("dinghy", 3_600) == 3_130
    assert sailing.corrected_seconds("catamaran", 3_600) == 4_235
    assert sailing.corrected_seconds("dinghy", 3_300) == 2_869
    assert sailing.speed_knots_x100(60, 3_600) == 600
    assert sailing.speed_knots_x100(60, 1_800) == 1_200
    assert sailing.place_points(1) == 10
    assert sailing.place_points(3) == 6
    assert sailing.place_points(9) == 0
    assert sailing.crew_ok("dinghy", 1) is True
    assert sailing.crew_ok("keelboat", 1) is False
    assert sailing.rig_ok(1_200) is True
    assert sailing.rig_ok(2_500) is True
    assert sailing.rig_ok(2_600) is False
    assert sailing.patch_cost_cents("spinnaker", 10) == 1_400
    assert sailing.patch_cost_cents("main", 10) == 900
    assert sailing.boat_fee_cents(60, "dinghy", "novice") == 2_250
    assert sailing.boat_fee_cents(120, "keelboat", "racing") == 6_480
    quote = sailing.quote_sailing("dinghy", "competent", 120, 60, 3_600, "main", 10)
    assert quote["boat_fee_cents"] == 3_600
    assert quote["corrected_seconds"] == 3_130
    assert quote["speed_knots_x100"] == 600
    assert quote["patch_cost_cents"] == 900
    with pytest.raises(ValidationError, match="class must"):
        sailing.corrected_seconds("submarine", 3_600)


def test_booking_rig_gate_checkout_and_outing(store: Store) -> None:
    boat = _boat(store)
    member = _member(store)
    booking = sailing.book_boat(
        store,
        int(boat["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
        1,
    )
    assert booking["fee_cents"] == 3_600
    slack = sailing.inspect_boat(
        store, int(boat["id"]), "2027-01-10T09:00:00Z", "Checker Cho", 3_000
    )
    assert (slack["passed"], slack["boat_status"]) == (0, "maintenance")
    with pytest.raises(ConflictError, match="rig inspection failed"):
        sailing.check_out_booking(store, int(booking["id"]))
    sound = sailing.inspect_boat(
        store, int(boat["id"]), "2027-01-10T09:30:00Z", "Checker Cho", 1_800
    )
    assert (sound["passed"], sound["boat_status"]) == (1, "ready")
    sailing.check_out_booking(store, int(booking["id"]))
    outing = sailing.record_outing(
        store,
        int(boat["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T11:00:00Z",
        60,
    )
    assert outing["speed_knots_x100"] == 600
    sailing.return_booking(store, int(booking["id"]))
    position = sailing.boat_position(store, int(boat["id"]))
    assert position["booking_fees_cents"] == 3_600
    assert position["distance_nm_x10"] == 60
    assert sailing.member_position(store, int(member["id"]))["outings"] == 1


def test_crew_minimum_and_class_mismatch_refusals(store: Store) -> None:
    keel = _boat(store, code="KEEL-1", boat_class="keelboat")
    member = _member(store)
    with pytest.raises(ConflictError, match="needs crew of 2"):
        sailing.book_boat(
            store,
            int(keel["id"]),
            int(member["id"]),
            "2027-01-10T10:00:00Z",
            "2027-01-10T12:00:00Z",
            1,
        )
    race = store.create(
        "sailing_races",
        {
            "title": "Winter series one",
            "boat_class": "dinghy",
            "starts_at": "2027-01-17T10:00:00Z",
            "ends_at": "2027-01-17T12:00:00Z",
            "course_nm_x10": 60,
        },
    )
    with pytest.raises(ValidationError, match="class does not match"):
        store.create(
            "sailing_entries",
            {"race_id": int(race["id"]), "boat_id": int(keel["id"]), "helm_id": int(member["id"])},
        )


def test_race_results_points_and_sail_repair(store: Store) -> None:
    slow = _boat(store, code="DING-1")
    fast = _boat(store, code="DING-2")
    helm_a = _member(store)
    helm_b = _member(store, email="bea@example.org")
    race = store.create(
        "sailing_races",
        {
            "title": "Winter series one",
            "boat_class": "dinghy",
            "starts_at": "2027-01-17T10:00:00Z",
            "ends_at": "2027-01-17T12:00:00Z",
            "course_nm_x10": 60,
        },
    )
    entry_a = store.create(
        "sailing_entries",
        {"race_id": int(race["id"]), "boat_id": int(slow["id"]), "helm_id": int(helm_a["id"])},
    )
    entry_b = store.create(
        "sailing_entries",
        {"race_id": int(race["id"]), "boat_id": int(fast["id"]), "helm_id": int(helm_b["id"])},
    )
    finished = sailing.finish_entry(store, int(entry_a["id"]), 3_600)
    assert finished["corrected_seconds"] == 3_130
    assert finished["speed_knots_x100"] == 600
    with pytest.raises(ConflictError, match="unsettled entries"):
        sailing.sail_race(store, int(race["id"]))
    sailing.finish_entry(store, int(entry_b["id"]), 3_300)
    sailing.sail_race(store, int(race["id"]))
    results = sailing.race_results(store, int(race["id"]))
    assert [row["boat_code"] for row in results] == ["DING-2", "DING-1"]
    assert [row["points"] for row in results] == [10, 8]
    sail = store.create(
        "sailing_sails",
        {"code": "SPIN-1", "boat_id": int(fast["id"]), "kind": "spinnaker", "area_m2_x10": 300},
    )
    store.transition("sailing_sails", int(sail["id"]), "repair")
    repaired = sailing.repair_sail(
        store, int(sail["id"]), "2027-01-18T09:00:00Z", "Sailmaker Sue", 10
    )
    assert repaired["cost_cents"] == 1_400
    assert repaired["sail_status"] == "in_use"


def test_mooring_assignment_occupies_and_releases(store: Store) -> None:
    boat = _boat(store)
    mooring = store.create(
        "sailing_moorings", {"code": "MOOR-1", "name": "North mooring", "depth_m_x10": 25}
    )
    assigned = sailing.assign_mooring(
        store, int(mooring["id"]), int(boat["id"]), "2027-01-05T09:00:00Z"
    )
    assert assigned["mooring_status"] == "occupied"
    other = store.create(
        "sailing_moorings", {"code": "MOOR-2", "name": "South mooring", "depth_m_x10": 30}
    )
    with pytest.raises(ConflictError, match="already holds"):
        sailing.assign_mooring(store, int(other["id"]), int(boat["id"]), "2027-01-06T09:00:00Z")
    released = sailing.release_mooring(store, int(assigned["id"]))
    assert released["mooring_status"] == "free"
    assert released["status"] == "released"
    position = sailing.boat_position(store, int(boat["id"]))
    assert position["active_moorings"] == 0
    assert position["race_finishes"] == 0


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    boat = _boat(store)
    member = _member(store)
    booking = sailing.book_boat(
        store,
        int(boat["id"]),
        int(member["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T12:00:00Z",
        1,
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "sailing catalogue")
    require_permission(viewer, "sailing quote")
    require_permission(operator, "sailing outing")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "sailing outing")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "sailing members")
    require_permission(ctx_factory("manager").actor, "sailing summary")
    summary = sailing.sailing_summary(store, JAN, MAR)
    assert summary["boats_by_class"]["dinghy"] == 1
    assert summary["bookings"] == 1
    assert summary["moorings_assigned"] == 0
    assert summary["outings"] == 0
    assert summary["races"] == 0
    assert summary["repair_cost_cents"] == 0
    assert summary["bookings"] == 1
    due = sailing.boat_bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = sailing.sailing_quote(
        ctx_factory("viewer"),
        {
            "boat_class": "dinghy",
            "level": "competent",
            "minutes": "120",
            "course_nm_x10": "60",
            "elapsed_seconds": "3600",
            "sail_kind": "main",
            "patch_dm2": "10",
        },
    )
    assert quote["corrected_seconds"] == 3_130
    boats = sailing.sailing_boats(ctx_factory("manager"), {"boat_class": "dinghy"})
    assert len(boats) == 1
