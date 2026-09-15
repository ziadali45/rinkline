"""Textile studio: warp maths, yarn stock, dye ratios, loom bookings (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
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
    run_cli_surface(
        ctx_factory,
        "textile studio",
        [
            viewer(
                textile.textile_catalogue,
                {},
                save="catalogue",
                checks=(("contains:loom_kinds", "floor"),),
            ),
            manager(
                textile.textile_loom_add,
                {
                    "code": "LOOM-9",
                    "name": "Big Floor Loom",
                    "kind": "floor",
                    "width_cm": "80",
                    "shafts": "8",
                },
                save="loom",
            ),
            manager(
                textile.textile_yarn_add,
                {
                    "code": "YARN-9",
                    "fibre": "wool",
                    "colour": "madder red",
                    "grams_total": "1000",
                    "grams_left": "1000",
                    "price_cents_per_100g": "800",
                },
                save="yarn",
            ),
            manager(
                textile.textile_member_add,
                {
                    "name": "Member Mia",
                    "email": "mia@example.org",
                    "tier": "member",
                    "joined_at": "2026-09-01T09:00:00Z",
                },
                save="member",
            ),
            manager(
                textile.textile_project_add,
                {
                    "member_id": ref("member"),
                    "loom_id": ref("loom"),
                    "title": "Winter Scarf",
                    "width_cm": "40",
                    "warp_cm": "200",
                    "sett_per_cm": "6",
                },
                save="project",
            ),
            operator(
                textile.textile_project_advance,
                {"project_id": ref("project"), "target": "weaving"},
                save="advanced",
                checks=(("status", "weaving"),),
            ),
            operator(
                textile.textile_book,
                {
                    "loom_id": ref("loom"),
                    "member_id": ref("member"),
                    "starts_at": "2027-01-10T10:00:00Z",
                    "ends_at": "2027-01-10T12:00:00Z",
                },
                save="booking",
                checks=(("fee_cents", 1200),),
            ),
            operator(
                textile.textile_booking_checkin,
                {"booking_id": ref("booking")},
                save="checked",
                checks=(("status", "checked_in"),),
            ),
            operator(
                textile.textile_booking_complete,
                {"booking_id": ref("booking")},
                save="completed",
                checks=(("status", "completed"),),
            ),
            operator(
                textile.textile_yarn_use,
                {
                    "yarn_lot_id": ref("yarn"),
                    "project_id": ref("project"),
                    "used_at": "2027-01-12T09:00:00Z",
                    "grams": "250",
                },
                save="used",
                checks=(("grams_left", 750),),
            ),
            operator(
                textile.textile_dye,
                {
                    "yarn_lot_id": ref("yarn"),
                    "dyed_at": "2027-01-14T09:00:00Z",
                    "dyer_name": "Dyer Dee",
                    "grams": "500",
                    "dye_grams": "20",
                    "shade": "deep madder",
                },
                save="dyed",
                checks=(("dye_bp", 400),),
            ),
            operator(
                textile.textile_inspect,
                {
                    "loom_id": ref("loom"),
                    "checked_at": "2027-01-15T09:00:00Z",
                    "checker_name": "Checker Cal",
                    "tension_bp": "8500",
                },
                save="inspected",
                checks=(("passed", 1),),
            ),
            manager(
                textile.textile_yarn_restock,
                {"yarn_lot_id": ref("yarn"), "grams": "250"},
                save="restocked",
                checks=(("grams_left", 500),),
            ),
            manager(textile.textile_looms, {"kind": "floor"}, checks=(("len", 1),)),
            manager(textile.textile_yarn, {"fibre": "wool"}, checks=(("len", 1),)),
            manager(textile.textile_members, {"tier": "member"}, checks=(("len", 1),)),
            manager(textile.textile_projects, {"loom_id": ref("loom")}, checks=(("len", 1),)),
            manager(textile.textile_bookings, {"loom_id": ref("loom")}, checks=(("len", 1),)),
            operator(
                textile.textile_book,
                {
                    "loom_id": ref("loom"),
                    "member_id": ref("member"),
                    "starts_at": "2027-01-20T10:00:00Z",
                    "ends_at": "2027-01-20T12:00:00Z",
                },
                save="spare",
            ),
            manager(
                textile.textile_bookings_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                save="due",
                checks=(("len", 1),),
            ),
            operator(
                textile.textile_booking_cancel,
                {"booking_id": ref("spare")},
                save="cancelled",
                checks=(("status", "cancelled"),),
            ),
            manager(
                textile.textile_loom_position,
                {"loom_id": ref("loom")},
                save="loom_pos",
                checks=(("inspections_passed", 1),),
            ),
            manager(
                textile.textile_project_position,
                {"project_id": ref("project")},
                save="project_pos",
                checks=(("yarn_used_grams", 250),),
            ),
            manager(
                textile.textile_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
                save="summary",
                checks=(("dye_batches", 1),),
            ),
            viewer(
                textile.textile_quote,
                {
                    "width_cm": "40",
                    "warp_cm": "200",
                    "sett_per_cm": "6",
                    "grams_per_metre": "2",
                    "minutes": "120",
                },
                save="quote",
                checks=(("warp_ends", 240),),
            ),
        ],
    )
