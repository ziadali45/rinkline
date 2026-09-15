"""Rowing services: outings, crew seats, launch gate, ergs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface
from rinkline import rowing_club as rowing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T09:30:00Z"
END = "2027-01-10T10:30:00Z"


def make_boat(store: Store, boat_class: str = "four", code: str = "ROW-1") -> int:
    weights = {"single": 14_000, "pair": 27_000, "four": 50_000, "eight": 96_000}
    spans = {"single": 1_600, "pair": 1_640, "four": 1_640, "eight": 1_640}
    boat = rowing.add_boat(store, code, "Swift", boat_class, weights[boat_class], spans[boat_class])
    return int(boat["id"])


def make_outing(store: Store, boat_id: int, crew_kind: str = "experienced") -> int:
    outing = rowing.plan_outing(store, boat_id, START, END, crew_kind, "member", 80, 15)
    return int(outing["id"])


def fill_four(store: Store, outing_id: int) -> None:
    for seat in range(1, 5):
        rowing.assign_seat(store, outing_id, seat, f"Rower {seat}", "rower", 80_000)
    rowing.assign_seat(store, outing_id, 0, "Cox Kim", "cox", 55_000)


def test_boat_derives_seats_and_ballast(store: Store) -> None:
    boat = rowing.add_boat(store, "ROW-9", "Light", "four", 48_000, 1_640)
    assert boat["seats"] == 4
    assert boat["ballast_grams"] == 2_000
    with pytest.raises(ValidationError, match="outside the double band"):
        rowing.add_boat(store, "ROW-10", "Wide", "double", 27_000, 1_680)


def test_outing_fee_river_and_overlap(store: Store) -> None:
    boat_id = make_boat(store)
    outing = rowing.plan_outing(store, boat_id, START, END, "novice", "guest", 80, 15)
    assert outing["fee_cents"] == 2_700
    assert outing["river"] == "open"
    assert outing["minutes"] == 60
    with pytest.raises(ConflictError, match="already out"):
        rowing.plan_outing(
            store,
            boat_id,
            "2027-01-10T09:30:00Z",
            "2027-01-10T10:30:00Z",
            "novice",
            "member",
            80,
            15,
        )
    later = rowing.plan_outing(
        store, boat_id, END, "2027-01-10T11:00:00Z", "novice", "member", 80, 15
    )
    assert later["status"] == "planned"


def test_restricted_and_closed_river_refuse(store: Store) -> None:
    boat_id = make_boat(store)
    with pytest.raises(ConflictError, match="bars novice"):
        rowing.plan_outing(store, boat_id, START, END, "novice", "member", 150, 15)
    rough = rowing.plan_outing(store, boat_id, START, END, "experienced", "member", 150, 15)
    assert rough["river"] == "restricted"
    with pytest.raises(ConflictError, match="river is closed"):
        rowing.plan_outing(
            store,
            boat_id,
            "2027-01-11T09:00:00Z",
            "2027-01-11T10:00:00Z",
            "experienced",
            "member",
            250,
            15,
        )


def test_seat_rules_and_cox(store: Store) -> None:
    boat_id = make_boat(store)
    outing_id = make_outing(store, boat_id)
    rowing.assign_seat(store, outing_id, 1, "Sam", "rower", 82_000)
    with pytest.raises(ConflictError, match="seat 1 is already filled"):
        rowing.assign_seat(store, outing_id, 1, "Jo", "rower", 80_000)
    with pytest.raises(ConflictError, match="already in this boat"):
        rowing.assign_seat(store, outing_id, 2, "Sam", "rower", 82_000)
    with pytest.raises(ValidationError, match="outside a four"):
        rowing.assign_seat(store, outing_id, 5, "Kit", "rower", 80_000)
    with pytest.raises(ValidationError, match="deadweight"):
        rowing.assign_seat(store, outing_id, 0, "Tiny Cox", "cox", 45_000)


def test_launch_needs_full_crew_and_cox(store: Store) -> None:
    boat_id = make_boat(store)
    outing_id = make_outing(store, boat_id)
    with pytest.raises(ConflictError, match="needs 4 rowers, has 0"):
        rowing.launch_outing(store, outing_id)
    for seat in range(1, 5):
        rowing.assign_seat(store, outing_id, seat, f"Rower {seat}", "rower", 80_000)
    with pytest.raises(ConflictError, match="with a cox or not at all"):
        rowing.launch_outing(store, outing_id)
    rowing.assign_seat(store, outing_id, 0, "Cox Kim", "cox", 55_000)
    launched = rowing.launch_outing(store, outing_id)
    assert launched["status"] == "launched"
    position = rowing.outing_position(store, outing_id)
    assert position["seats_filled"] == 4
    assert position["average_rower_grams"] == 80_000
    assert len(position["crew"]) == 5


def test_single_launches_without_cox(store: Store) -> None:
    boat_id = make_boat(store, "single", "ROW-S")
    outing_id = make_outing(store, boat_id)
    with pytest.raises(ValidationError, match="carries no cox"):
        rowing.assign_seat(store, outing_id, 0, "Cox Kim", "cox", 55_000)
    rowing.assign_seat(store, outing_id, 1, "Solo Sam", "rower", 75_000)
    assert rowing.launch_outing(store, outing_id)["status"] == "launched"


def test_cancel_refund_and_boat_position(store: Store) -> None:
    boat_id = make_boat(store)
    outing_id = make_outing(store, boat_id)
    cancelled = rowing.cancel_outing(store, outing_id, "2027-01-01T09:00:00Z")
    assert cancelled["refund_cents"] == 1_620
    position = rowing.boat_position(store, boat_id)
    assert position["refunds_cents"] == 1_620
    assert position["fees_cents"] == 0
    with pytest.raises(ConflictError, match="already cancelled"):
        rowing.cancel_outing(store, outing_id, "2027-01-02T09:00:00Z")


def test_erg_split_fastest_and_void(store: Store) -> None:
    slow = rowing.record_erg(store, "Sam", 2_000, 440, "2027-01-05T08:00:00Z")
    fast = rowing.record_erg(store, "Jo", 2_000, 400, "2027-01-05T09:00:00Z")
    assert slow["split_seconds"] == 110
    assert fast["projected_2000m_seconds"] == 400
    rows = rowing.fastest_ergs(store, 2_000)
    assert [row["rower_name"] for row in rows] == ["Jo", "Sam"]
    assert rows[0]["place"] == 1
    with pytest.raises(ValidationError, match="not believable"):
        rowing.record_erg(store, "Kit", 2_000, 200, "2027-01-05T10:00:00Z")


def test_summary_window(store: Store) -> None:
    boat_id = make_boat(store)
    outing_id = make_outing(store, boat_id)
    fill_four(store, outing_id)
    rowing.record_erg(store, "Sam", 2_000, 420, "2027-01-05T08:00:00Z")
    summary = rowing.rowing_summary(store, JAN, FEB)
    assert summary["boats_by_class"]["four"] == 1
    assert summary["outings"] == 1
    assert summary["fees_cents"] == 1_800
    assert summary["erg_tests"] == 1
    assert summary["crew_assigned"] == 5


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "rowing quote")
    require_permission(ctx_factory("operator").actor, "rowing launch")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "rowing crew")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "rowing summary")
    require_permission(ctx_factory("manager").actor, "rowing summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "rowing club",
        [
            manager(
                rowing.boat_add,
                {
                    "code": "ROW-C",
                    "name": "Cli Four",
                    "boat_class": "four",
                    "weight_grams": "50000",
                    "span_mm": "1640",
                },
                save="boat",
            ),
            operator(
                rowing.outing_plan,
                {
                    "boat_id": ref("boat"),
                    "starts_at": START,
                    "ends_at": END,
                    "crew_kind": "experienced",
                    "member_kind": "member",
                    "flow_cm_s": "80",
                    "wind_kmh": "15",
                },
                save="outing",
            ),
            *(
                operator(
                    rowing.seat_assign,
                    {
                        "outing_id": ref("outing"),
                        "seat_number": str(seat),
                        "rower_name": f"Rower {seat}",
                        "role": "rower",
                        "weight_grams": "80000",
                    },
                )
                for seat in range(1, 5)
            ),
            operator(
                rowing.seat_assign,
                {
                    "outing_id": ref("outing"),
                    "seat_number": "0",
                    "rower_name": "Cox Kim",
                    "role": "cox",
                    "weight_grams": "55000",
                },
            ),
            operator(rowing.launch, {"id": ref("outing")}, checks=(("status", "launched"),)),
            operator(rowing.complete, {"id": ref("outing")}, checks=(("status", "completed"),)),
            operator(
                rowing.erg,
                {
                    "rower_name": "Sam",
                    "distance_m": "2000",
                    "seconds": "420",
                    "tested_at": "2027-01-05T08:00:00Z",
                },
                save="erg",
                checks=(("split_seconds", 105),),
            ),
            manager(
                rowing.quote,
                {"boat_class": "four", "member_kind": "member", "minutes": "60"},
                checks=(("fee_cents", 1800),),
            ),
            manager(
                rowing.list_boats,
                {"boat_class": "four"},
                save="boats",
                checks=(("list:code", ["ROW-C"]),),
            ),
            manager(
                rowing.summary,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
                save="summary",
                checks=(("outings", 1),),
            ),
        ],
    )


def test_erg_personal_best_and_missing(store: Store) -> None:
    rowing.record_erg(store, "Sam", 2_000, 440, "2027-01-05T08:00:00Z")
    rowing.record_erg(store, "Sam", 2_000, 420, "2027-01-06T08:00:00Z")
    rowing.record_erg(store, "Sam", 1_000, 200, "2027-01-06T09:00:00Z")
    best = rowing.erg_personal_best(store, "Sam", 2_000)
    assert best["split_seconds"] == 105
    assert best["pieces_recorded"] == 2
    with pytest.raises(ConflictError, match="no recorded 5000"):
        rowing.erg_personal_best(store, "Sam", 5_000)
    with pytest.raises(ValidationError, match="at least 100"):
        rowing.erg_personal_best(store, "Sam", 50)


def test_second_boat_isolation(store: Store) -> None:
    first_id = make_boat(store, "four", "ROW-A")
    second_id = make_boat(store, "single", "ROW-B")
    first_outing = make_outing(store, first_id)
    fill_four(store, first_outing)
    rowing.launch_outing(store, first_outing)
    second_position = rowing.boat_position(store, second_id)
    assert second_position["outings_planned"] == 0
    assert second_position["fees_cents"] == 0
    first_position = rowing.boat_position(store, first_id)
    assert first_position["fees_cents"] == 1_800


def test_sideline_boat_refuses_outing(store: Store) -> None:
    boat_id = make_boat(store)
    store.transition("rowing_boats", boat_id, "out_of_service")
    with pytest.raises(ConflictError, match="is out_of_service"):
        make_outing(store, boat_id)
    store.transition("rowing_boats", boat_id, "in_service")
    assert make_outing(store, boat_id) > 0


def test_withdrawn_seat_can_be_refilled(store: Store) -> None:
    boat_id = make_boat(store)
    outing_id = make_outing(store, boat_id)
    seat = rowing.assign_seat(store, outing_id, 1, "Sam", "rower", 82_000)
    store.transition("rowing_crew", int(seat["id"]), "withdrawn")
    refill = rowing.assign_seat(store, outing_id, 1, "Jo", "rower", 80_000)
    assert refill["rower_seats_filled"] == 1
    position = rowing.outing_position(store, outing_id)
    assert [row["rower_name"] for row in position["crew"]] == ["Jo"]


def test_cli_boat_lifecycle_and_personal_best(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    boat = rowing.boat_add(
        manager,
        {
            "code": "ROW-L",
            "name": "Lifecycle",
            "boat_class": "single",
            "weight_grams": "14000",
            "span_mm": "1600",
        },
    )
    boat_id = str(boat["id"])
    assert rowing.boat_sideline(manager, {"id": boat_id})["status"] == "out_of_service"
    assert rowing.boat_return(manager, {"id": boat_id})["status"] == "in_service"
    rowing.erg(
        operator,
        {
            "rower_name": "Jo",
            "distance_m": "2000",
            "seconds": "430",
            "tested_at": "2027-01-06T08:00:00Z",
        },
    )
    best = rowing.personal_best(manager, {"rower_name": "Jo", "distance_m": "2000"})
    assert best["split_seconds"] == 108
    assert rowing.boat_retire(manager, {"id": boat_id})["status"] == "retired"


def test_erg_void_removes_from_fastest(store: Store) -> None:
    erg = rowing.record_erg(store, "Sam", 2_000, 400, "2027-01-05T08:00:00Z")
    store.transition("rowing_erg_tests", int(erg["id"]), "void")
    assert rowing.fastest_ergs(store, 2_000) == []


def test_outing_too_short_refused(store: Store) -> None:
    boat_id = make_boat(store)
    with pytest.raises(ValidationError, match="15 minutes"):
        rowing.plan_outing(
            store,
            boat_id,
            START,
            "2027-01-10T09:40:00Z",
            "experienced",
            "member",
            80,
            15,
        )
