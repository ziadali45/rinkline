"""Model railway: scale speed, exhibition fees, faults, sessions (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from cli_surface import manager, operator, ref, run_cli_surface, viewer
from rinkline import model_railway as rail
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Store
from test_model_railway_domain import _exhibition, _layout, _loco

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_faults_ground_loco_and_resolve_returns_it(store: Store) -> None:
    layout = _layout(store)
    loco = _loco(store, int(layout["id"]))
    fault = rail.report_fault(
        store, int(loco["id"]), "2027-01-12T09:00:00Z", "Reporter Rae", "motor", "grounded"
    )
    assert fault["priority_bp"] == 8_000
    assert store.get("rail_locomotives", int(loco["id"]))["status"] == "under_repair"
    minor = rail.report_fault(
        store, int(loco["id"]), "2027-01-13T09:00:00Z", "Reporter Rae", "coupling", "minor"
    )
    open_rows = rail.open_faults(store, datetime(2027, 1, 22, tzinfo=UTC))
    assert [row["id"] for row in open_rows] == [fault["id"], minor["id"]]
    assert open_rows[0]["age_days"] == 10
    assert open_rows[0]["priority_bp"] == 9_000
    assert open_rows[0]["locomotive_code"] == "LOCO-1"
    resolved = rail.resolve_fault(store, int(fault["id"]), 1_250)
    assert resolved["status"] == "resolved"
    assert resolved["cost_cents"] == 1_250
    assert resolved["locomotive_status"] == "under_repair"
    rail.start_repair(store, int(minor["id"]))
    cleared = rail.resolve_fault(store, int(minor["id"]), 300)
    assert cleared["locomotive_status"] == "available"
    summary = rail.railway_summary(store, JAN, MAR)
    assert summary["faults"] == 2
    assert summary["repair_cost_cents"] == 1_550
    assert summary["layouts_by_scale"]["oo"] == 1
    assert summary["locos_by_power"]["dcc"] == 1


def test_exhibitions_due_and_summary_window(store: Store) -> None:
    layout = _layout(store)
    show = _exhibition(store)
    rail.enter_exhibition(
        store, int(show["id"]), int(layout["id"]), "Operator Ola", "ola@example.org"
    )
    rail.record_session(
        store,
        int(layout["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T16:00:00Z",
        "Operator Ola",
        20,
        0,
    )
    due = rail.exhibitions_due(store, JAN, 60)
    assert len(due) == 1
    assert due[0]["entered"] == 1
    assert due[0]["places_left"] == 1
    assert due[0]["days_left"] == 36
    assert rail.exhibitions_due(store, JAN, 10) == []
    summary = rail.railway_summary(store, JAN, MAR)
    assert summary["exhibitions"] == 1
    assert summary["sessions"] == 1
    assert summary["trains_run"] == 20
    assert summary["entries_by_status"]["entered"] == 1


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "modelrailway quote")
    require_permission(ctx_factory("operator").actor, "modelrailway enter")
    require_permission(ctx_factory("operator").actor, "modelrailway fault-report")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "modelrailway layouts")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "modelrailway fault-resolve")
    require_permission(ctx_factory("manager").actor, "modelrailway summary")


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    run_cli_surface(
        ctx_factory,
        "model railway",
        [
            viewer(rail.rail_catalogue, {}, save="catalogue", checks=(("contains:scales", "oo"),)),
            manager(
                rail.rail_layout_add,
                {
                    "code": "LAY-9",
                    "name": "Harbour Branch",
                    "scale": "oo",
                    "gauge_mm": "16",
                    "frontage_m": "6",
                    "length_m": "8",
                    "owner_name": "Owner Olive",
                },
                save="layout",
            ),
            manager(
                rail.rail_loco_add,
                {
                    "code": "LOCO-9",
                    "name": "Harbour Pilot",
                    "layout_id": ref("layout"),
                    "scale": "oo",
                    "power_kind": "dcc",
                    "decoder_address": "9",
                    "weight_grams": "380",
                },
                save="loco",
            ),
            manager(
                rail.rail_exhibition_add,
                {
                    "title": "Spring Show",
                    "starts_at": "2027-03-06T09:00:00Z",
                    "ends_at": "2027-03-07T17:00:00Z",
                    "venue": "Sports Hall",
                    "capacity": "10",
                    "base_fee_cents": "2000",
                },
                save="show",
            ),
            operator(
                rail.rail_enter,
                {
                    "exhibition_id": ref("show"),
                    "layout_id": ref("layout"),
                    "operator_name": "Operator Ola",
                    "operator_email": "ola@example.org",
                },
                save="entry",
                checks=(("fee_cents", 5900),),
            ),
            manager(
                rail.rail_entry_confirm,
                {"entry_id": ref("entry")},
                checks=(("status", "confirmed"),),
            ),
            operator(
                rail.rail_session_record,
                {
                    "layout_id": ref("layout"),
                    "starts_at": "2027-01-10T10:00:00Z",
                    "ends_at": "2027-01-10T16:00:00Z",
                    "operator_name": "Operator Ola",
                    "trains_run": "40",
                    "derailments": "1",
                },
                save="session",
                checks=(("derailment_bp", 250),),
            ),
            operator(
                rail.rail_fault_report,
                {
                    "locomotive_id": ref("loco"),
                    "reported_at": "2027-01-12T09:00:00Z",
                    "reporter_name": "Reporter Rae",
                    "kind": "pickup",
                    "severity": "major",
                },
                save="fault",
            ),
            operator(
                rail.rail_fault_repair,
                {"fault_id": ref("fault")},
                checks=(("status", "in_workshop"),),
            ),
            manager(
                rail.rail_fault_resolve,
                {"fault_id": ref("fault"), "cost_cents": "750"},
                save="resolved",
                checks=(("status", "resolved"),),
            ),
            manager(rail.rail_layouts, {"scale": "oo"}, checks=(("len", 1),)),
            manager(rail.rail_locos, {"layout_id": ref("layout")}, checks=(("len", 1),)),
            manager(rail.rail_exhibitions, {"status": "scheduled"}, checks=(("len", 1),)),
            manager(rail.rail_entries, {"exhibition_id": ref("show")}, checks=(("len", 1),)),
            manager(rail.rail_sessions, {"layout_id": ref("layout")}, checks=(("len", 1),)),
            manager(rail.rail_faults, {"kind": "pickup"}, checks=(("len", 1),)),
            manager(rail.rail_faults_open, {"at": "2027-01-20T09:00:00Z"}, checks=(("", []),)),
            manager(
                rail.rail_exhibitions_due,
                {"at": "2027-01-01T09:00:00Z", "within_days": "90"},
                save="due",
                checks=(("len", 1),),
            ),
            manager(
                rail.rail_layout_position,
                {"layout_id": ref("layout")},
                save="position",
                checks=(("trains_run", 40),),
            ),
            manager(
                rail.rail_exhibition_position,
                {"exhibition_id": ref("show")},
                save="show_position",
                checks=(("entered", 1),),
            ),
            manager(
                rail.rail_summary_cmd,
                {"from": "2027-01-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"},
                save="summary",
                checks=(("exhibitions", 1),),
            ),
            viewer(
                rail.rail_quote,
                {
                    "scale": "oo",
                    "model_mm_per_second": "300",
                    "rise_mm": "25",
                    "run_mm": "1000",
                    "frontage_m": "6",
                },
                save="quote",
                checks=(("speed_tenths_kmh", 820),),
            ),
            operator(
                rail.rail_entry_withdraw,
                {"entry_id": ref("entry")},
                save="withdrawn",
                checks=(("status", "withdrawn"),),
            ),
        ],
    )
