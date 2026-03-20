"""Textile studio: warp maths, yarn stock, dye ratios, loom bookings (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import textile_studio as textile
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Store
from test_textile_studio_domain import _loom, _member, _yarn

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_inspection_sidelines_and_returns_loom(store: Store) -> None:
    loom = _loom(store)
    failed = textile.inspect_loom(
        store, int(loom["id"]), "2027-01-12T09:00:00Z", "Checker Cal", 5_000
    )
    assert failed["passed"] == 0
    assert failed["loom_status"] == "under_repair"
    passed = textile.inspect_loom(
        store, int(loom["id"]), "2027-01-19T09:00:00Z", "Checker Cal", 8_500
    )
    assert passed["passed"] == 1
    assert passed["loom_status"] == "available"
    position = textile.loom_position(store, int(loom["id"]))
    assert position["inspections"] == 2
    assert position["inspections_passed"] == 1


def test_bookings_due_and_summary(store: Store) -> None:
    loom = _loom(store)
    member = _member(store)
    _yarn(store)
    textile.book_loom(
        store,
        int(loom["id"]),
        int(member["id"]),
        "2027-01-20T10:00:00Z",
        "2027-01-20T12:00:00Z",
    )
    due = textile.bookings_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["loom_code"] == "LOOM-1"
    assert due[0]["minutes"] == 120
    assert textile.bookings_due(store, JAN, 10) == []
    summary = textile.textile_summary(store, JAN, MAR)
    assert summary["bookings"] == 1
    assert summary["looms_by_kind"]["floor"] == 1
    assert summary["yarn_by_fibre"]["wool"] == 1
    assert summary["yarn_left_grams"] == 1_000
    assert summary["members_by_tier"]["member"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "textile quote")
    require_permission(ctx_factory("operator").actor, "textile book")
    require_permission(ctx_factory("operator").actor, "textile dye")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "textile members")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "textile yarn-restock")
    require_permission(ctx_factory("manager").actor, "textile summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = textile.textile_catalogue(ctx_factory("viewer"), {})
    assert "floor" in catalogue["loom_kinds"]
    loom = textile.textile_loom_add(
        manager,
        {
            "code": "LOOM-9",
            "name": "Big Floor Loom",
            "kind": "floor",
            "width_cm": "80",
            "shafts": "8",
        },
    )
    yarn = textile.textile_yarn_add(
        manager,
        {
            "code": "YARN-9",
            "fibre": "wool",
            "colour": "madder red",
            "grams_total": "1000",
            "grams_left": "1000",
            "price_cents_per_100g": "800",
        },
    )
    member = textile.textile_member_add(
        manager,
        {
            "name": "Member Mia",
            "email": "mia@example.org",
            "tier": "member",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    project = textile.textile_project_add(
        manager,
        {
            "member_id": str(member["id"]),
            "loom_id": str(loom["id"]),
            "title": "Winter Scarf",
            "width_cm": "40",
            "warp_cm": "200",
            "sett_per_cm": "6",
        },
    )
    advanced = textile.textile_project_advance(
        operator, {"project_id": str(project["id"]), "target": "weaving"}
    )
    assert advanced["status"] == "weaving"
    booking = textile.textile_book(
        operator,
        {
            "loom_id": str(loom["id"]),
            "member_id": str(member["id"]),
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T12:00:00Z",
        },
    )
    assert booking["fee_cents"] == 1_200
    checked = textile.textile_booking_checkin(operator, {"booking_id": str(booking["id"])})
    assert checked["status"] == "checked_in"
    completed = textile.textile_booking_complete(operator, {"booking_id": str(booking["id"])})
    assert completed["status"] == "completed"
    used = textile.textile_yarn_use(
        operator,
        {
            "yarn_lot_id": str(yarn["id"]),
            "project_id": str(project["id"]),
            "used_at": "2027-01-12T09:00:00Z",
            "grams": "250",
        },
    )
    assert used["grams_left"] == 750
    dyed = textile.textile_dye(
        operator,
        {
            "yarn_lot_id": str(yarn["id"]),
            "dyed_at": "2027-01-14T09:00:00Z",
            "dyer_name": "Dyer Dee",
            "grams": "500",
            "dye_grams": "20",
            "shade": "deep madder",
        },
    )
    assert dyed["dye_bp"] == 400
    inspected = textile.textile_inspect(
        operator,
        {
            "loom_id": str(loom["id"]),
            "checked_at": "2027-01-15T09:00:00Z",
            "checker_name": "Checker Cal",
            "tension_bp": "8500",
        },
    )
    assert inspected["passed"] == 1
    restocked = textile.textile_yarn_restock(
        manager, {"yarn_lot_id": str(yarn["id"]), "grams": "250"}
    )
    assert restocked["grams_left"] == 500
    assert len(textile.textile_looms(manager, {"kind": "floor"})) == 1
    assert len(textile.textile_yarn(manager, {"fibre": "wool"})) == 1
    assert len(textile.textile_members(manager, {"tier": "member"})) == 1
    assert len(textile.textile_projects(manager, {"loom_id": str(loom["id"])})) == 1
    assert len(textile.textile_bookings(manager, {"loom_id": str(loom["id"])})) == 1
    spare = textile.textile_book(
        operator,
        {
            "loom_id": str(loom["id"]),
            "member_id": str(member["id"]),
            "starts_at": "2027-01-20T10:00:00Z",
            "ends_at": "2027-01-20T12:00:00Z",
        },
    )
    due = textile.textile_bookings_due(manager, {"at": "2027-01-01T09:00:00Z", "within_days": "90"})
    assert len(due) == 1
    cancelled = textile.textile_booking_cancel(operator, {"booking_id": str(spare["id"])})
    assert cancelled["status"] == "cancelled"
    loom_pos = textile.textile_loom_position(manager, {"loom_id": str(loom["id"])})
    assert loom_pos["inspections_passed"] == 1
    project_pos = textile.textile_project_position(manager, {"project_id": str(project["id"])})
    assert project_pos["yarn_used_grams"] == 250
    summary = textile.textile_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary["dye_batches"] == 1
    quote = textile.textile_quote(
        ctx_factory("viewer"),
        {
            "width_cm": "40",
            "warp_cm": "200",
            "sett_per_cm": "6",
            "grams_per_metre": "2",
            "minutes": "120",
        },
    )
    assert quote["warp_ends"] == 240
