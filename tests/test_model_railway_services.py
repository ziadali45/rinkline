"""Model railway: scale speed, exhibition fees, faults, sessions (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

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
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = rail.rail_catalogue(ctx_factory("viewer"), {})
    assert "oo" in catalogue["scales"]
    layout = rail.rail_layout_add(
        manager,
        {
            "code": "LAY-9",
            "name": "Harbour Branch",
            "scale": "oo",
            "gauge_mm": "16",
            "frontage_m": "6",
            "length_m": "8",
            "owner_name": "Owner Olive",
        },
    )
    loco = rail.rail_loco_add(
        manager,
        {
            "code": "LOCO-9",
            "name": "Harbour Pilot",
            "layout_id": str(layout["id"]),
            "scale": "oo",
            "power_kind": "dcc",
            "decoder_address": "9",
            "weight_grams": "380",
        },
    )
    show = rail.rail_exhibition_add(
        manager,
        {
            "title": "Spring Show",
            "starts_at": "2027-03-06T09:00:00Z",
            "ends_at": "2027-03-07T17:00:00Z",
            "venue": "Sports Hall",
            "capacity": "10",
            "base_fee_cents": "2000",
        },
    )
    entry = rail.rail_enter(
        operator,
        {
            "exhibition_id": str(show["id"]),
            "layout_id": str(layout["id"]),
            "operator_name": "Operator Ola",
            "operator_email": "ola@example.org",
        },
    )
    assert entry["fee_cents"] == 5_900
    assert rail.rail_entry_confirm(manager, {"entry_id": str(entry["id"])})["status"] == "confirmed"
    session = rail.rail_session_record(
        operator,
        {
            "layout_id": str(layout["id"]),
            "starts_at": "2027-01-10T10:00:00Z",
            "ends_at": "2027-01-10T16:00:00Z",
            "operator_name": "Operator Ola",
            "trains_run": "40",
            "derailments": "1",
        },
    )
    assert session["derailment_bp"] == 250
    fault = rail.rail_fault_report(
        operator,
        {
            "locomotive_id": str(loco["id"]),
            "reported_at": "2027-01-12T09:00:00Z",
            "reporter_name": "Reporter Rae",
            "kind": "pickup",
            "severity": "major",
        },
    )
    assert (
        rail.rail_fault_repair(operator, {"fault_id": str(fault["id"])})["status"] == "in_workshop"
    )
    resolved = rail.rail_fault_resolve(manager, {"fault_id": str(fault["id"]), "cost_cents": "750"})
    assert resolved["status"] == "resolved"
    assert len(rail.rail_layouts(manager, {"scale": "oo"})) == 1
    assert len(rail.rail_locos(manager, {"layout_id": str(layout["id"])})) == 1
    assert len(rail.rail_exhibitions(manager, {"status": "scheduled"})) == 1
    assert len(rail.rail_entries(manager, {"exhibition_id": str(show["id"])})) == 1
    assert len(rail.rail_sessions(manager, {"layout_id": str(layout["id"])})) == 1
    assert len(rail.rail_faults(manager, {"kind": "pickup"})) == 1
    assert rail.rail_faults_open(manager, {"at": "2027-01-20T09:00:00Z"}) == []
    due = rail.rail_exhibitions_due(manager, {"at": "2027-01-01T09:00:00Z", "within_days": "90"})
    assert len(due) == 1
    position = rail.rail_layout_position(manager, {"layout_id": str(layout["id"])})
    assert position["trains_run"] == 40
    show_position = rail.rail_exhibition_position(manager, {"exhibition_id": str(show["id"])})
    assert show_position["entered"] == 1
    summary = rail.rail_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-04-01T00:00:00Z"}
    )
    assert summary["exhibitions"] == 1
    quote = rail.rail_quote(
        ctx_factory("viewer"),
        {
            "scale": "oo",
            "model_mm_per_second": "300",
            "rise_mm": "25",
            "run_mm": "1000",
            "frontage_m": "6",
        },
    )
    assert quote["speed_tenths_kmh"] == 820
    withdrawn = rail.rail_entry_withdraw(operator, {"entry_id": str(entry["id"])})
    assert withdrawn["status"] == "withdrawn"
