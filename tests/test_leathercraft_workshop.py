"""Leathercraft workshop: hide yield, stitching, dye, stropping."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import leathercraft_workshop as leather
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _bench(store: Store) -> Record:
    return store.create(
        "leather_benches", {"code": "BENCH-1", "name": "Cutting bench", "kind": "cutting"}
    )


def _member(store: Store, skill: str = "intermediate") -> Record:
    return store.create(
        "leather_members",
        {
            "name": "Maker Mel",
            "skill": skill,
            "joined_at": "2026-09-01T09:00:00Z",
            "email": "mel@example.org",
        },
    )


def _hide(store: Store, area: int = 200, species: str = "cow", code: str = "COW-1") -> Record:
    return store.create(
        "leather_hides",
        {
            "code": code,
            "species": species,
            "thickness_mm_x10": 25,
            "area_dm2_total": area,
            "area_dm2_left": area,
            "price_cents_per_dm2": 120,
        },
    )


def _project(store: Store, member_id: int) -> Record:
    return store.create(
        "leather_projects",
        {
            "member_id": member_id,
            "title": "Bifold wallet",
            "item": "wallet",
            "species": "cow",
            "area_dm2": 20,
            "seam_cm": 50,
        },
    )


def test_yield_stitch_thread_and_dye_arithmetic_exact() -> None:
    assert leather.usable_dm2("cow", 200) == 184
    assert leather.usable_dm2("goat", 200) == 164
    assert leather.hides_needed("cow", 200, 300) == 2
    assert leather.hides_needed("cow", 200, 184) == 1
    assert leather.stitch_count(50, 60) == 300
    assert leather.stitch_count(51, 55) == 281
    assert leather.thread_mm(50) == 2_100
    assert leather.stitch_passed("wallet", 60) is True
    assert leather.stitch_passed("wallet", 80) is False
    assert leather.stitch_passed("gloves", 80) is True
    assert leather.dye_ml("tan", 20, 2) == 240
    assert leather.dye_ml("black", 10, 1) == 80
    assert leather.bench_fee_cents(120, "beginner") == 2_400
    assert leather.bench_fee_cents(60, "advanced") == 750
    assert leather.angle_sound("knife", 25) is True
    assert leather.angle_sound("knife", 40) is False
    quote = leather.quote_leather("cow", 200, 20, 50, 60, "tan", 2, "intermediate", 120)
    assert quote["usable_dm2_per_hide"] == 184
    assert quote["hides_needed"] == 1
    assert quote["stitches"] == 300
    assert quote["thread_mm"] == 2_100
    assert quote["dye_ml"] == 240
    assert quote["bench_fee_cents"] == 1_800
    with pytest.raises(ValidationError, match="species must"):
        leather.usable_dm2("dragon", 200)


def test_project_from_cut_to_dyed_finish(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    hide = _hide(store)
    leather.advance_project(store, int(project["id"]), "cutting")
    with pytest.raises(ConflictError, match="cut no leather"):
        leather.advance_project(store, int(project["id"]), "stitching")
    cut = leather.cut_leather(
        store, int(project["id"]), int(hide["id"]), 20, "2027-01-10T10:00:00Z"
    )
    assert cut["cost_cents"] == 2_400
    assert cut["area_dm2_left"] == 180
    leather.advance_project(store, int(project["id"]), "stitching")
    coarse = leather.record_stitching(
        store, int(project["id"]), "2027-01-11T09:00:00Z", "Stitcher Sue", 50, 80
    )
    assert coarse["passed"] is False
    assert coarse["stitches"] == 400
    leather.advance_project(store, int(project["id"]), "edging")
    dyed = leather.apply_dye(store, int(project["id"]), "tan", 2, "2027-01-12T09:00:00Z")
    assert dyed["ml_used"] == 240
    with pytest.raises(ConflictError, match="no passed stitching"):
        leather.advance_project(store, int(project["id"]), "finished")
    fine = leather.record_stitching(
        store, int(project["id"]), "2027-01-13T09:00:00Z", "Stitcher Sue", 50, 60
    )
    assert fine["passed"] is True
    assert fine["thread_mm"] == 2_100
    finished = leather.advance_project(store, int(project["id"]), "finished")
    assert finished["status"] == "finished"
    position = leather.project_position(store, int(project["id"]))
    assert position["cut_dm2"] == 20
    assert position["leather_cost_cents"] == 2_400
    assert position["dye_ml_used"] == 240


def test_hide_species_stock_and_restock_refusals(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    goat = _hide(store, species="goat", code="GOAT-1")
    with pytest.raises(ValidationError, match="species does not match"):
        leather.cut_leather(store, int(project["id"]), int(goat["id"]), 5, "2027-01-10T10:00:00Z")
    small = _hide(store, area=30, code="COW-2")
    with pytest.raises(ConflictError, match="holds 30 dm2"):
        leather.cut_leather(store, int(project["id"]), int(small["id"]), 31, "2027-01-10T10:00:00Z")
    cut = leather.cut_leather(
        store, int(project["id"]), int(small["id"]), 15, "2027-01-10T11:00:00Z"
    )
    assert cut["hide_status"] == "low"
    restocked = leather.restock_hide(store, int(small["id"]), 15)
    assert restocked["area_dm2_left"] == 30
    assert store.get("leather_hides", int(small["id"]))["status"] == "available"
    with pytest.raises(ConflictError, match="original area"):
        leather.restock_hide(store, int(small["id"]), 1)


def test_thread_use_draws_lot_and_refuses_overdraw(store: Store) -> None:
    member = _member(store)
    project = _project(store, int(member["id"]))
    lot = store.create(
        "leather_thread_lots",
        {
            "code": "THREAD-1",
            "colour": "tan",
            "metres_total": 100,
            "metres_left": 100,
            "price_cents_per_metre": 15,
        },
    )
    used = leather.use_thread(store, int(project["id"]), int(lot["id"]), 3, "2027-01-11T10:00:00Z")
    assert used["cost_cents"] == 45
    assert used["metres_left"] == 97
    position = leather.project_position(store, int(project["id"]))
    assert position["thread_metres_used"] == 3
    assert position["thread_cost_cents"] == 45
    with pytest.raises(ConflictError, match="holds 97 metres"):
        leather.use_thread(store, int(project["id"]), int(lot["id"]), 98, "2027-01-11T11:00:00Z")


def test_booking_bench_cycle_and_tool_stropping(store: Store) -> None:
    bench = _bench(store)
    member = _member(store, skill="beginner")
    booking = leather.book_bench(
        store, int(bench["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    assert booking["fee_cents"] == 2_400
    with pytest.raises(ConflictError, match="bench already booked"):
        leather.book_bench(
            store,
            int(bench["id"]),
            int(member["id"]),
            "2027-01-10T11:00:00Z",
            "2027-01-10T13:00:00Z",
        )
    leather.check_in_bench_booking(store, int(booking["id"]))
    assert store.get("leather_benches", int(bench["id"]))["status"] == "in_use"
    leather.complete_bench_booking(store, int(booking["id"]))
    assert store.get("leather_benches", int(bench["id"]))["status"] == "available"
    assert leather.bench_position(store, int(bench["id"]))["booking_fees_cents"] == 2_400
    tool = store.create(
        "leather_tools", {"code": "KNIFE-1", "name": "Clicking knife", "kind": "knife"}
    )
    wrong = leather.strop_tool(store, int(tool["id"]), "2027-01-11T09:00:00Z", "Stropper Sam", 40)
    assert (wrong["passed"], wrong["tool_status"]) == (0, "damaged")
    right = leather.strop_tool(store, int(tool["id"]), "2027-01-11T10:00:00Z", "Stropper Sam", 25)
    assert (right["passed"], right["tool_status"]) == (1, "sharp")


def test_permissions_summary_and_cli(store: Store, ctx_factory: Ctx) -> None:
    bench = _bench(store)
    member = _member(store)
    booking = leather.book_bench(
        store, int(bench["id"]), int(member["id"]), "2027-01-10T10:00:00Z", "2027-01-10T12:00:00Z"
    )
    viewer = ctx_factory("viewer").actor
    operator = ctx_factory("operator").actor
    require_permission(viewer, "leather catalogue")
    require_permission(viewer, "leather quote")
    require_permission(operator, "leather cut")
    with pytest.raises(PermissionDeniedError):
        require_permission(viewer, "leather cut")
    with pytest.raises(PermissionDeniedError):
        require_permission(operator, "leather members")
    require_permission(ctx_factory("manager").actor, "leather summary")
    summary = leather.leather_summary(store, JAN, MAR)
    assert summary["benches_by_kind"]["cutting"] == 1
    assert summary["bookings"] == 1
    assert summary["thread_uses"] == 0
    assert summary["thread_metres_left"] == 0
    assert summary["area_dm2_left"] == 0
    assert summary["cuts"] == 0
    assert summary["stitchings"] == 0
    due = leather.bench_bookings_due(store, JAN, 90)
    assert [row["id"] for row in due] == [booking["id"]]
    assert due[0]["minutes"] == 120
    quote = leather.leather_quote(
        ctx_factory("viewer"),
        {
            "species": "cow",
            "hide_dm2": "200",
            "project_dm2": "20",
            "seam_cm": "50",
            "stitches_per_cm_x10": "60",
            "colour": "tan",
            "coats": "2",
            "skill": "intermediate",
            "minutes": "120",
        },
    )
    assert quote["stitches"] == 300
    benches = leather.leather_benches(ctx_factory("manager"), {"kind": "cutting"})
    assert len(benches) == 1
