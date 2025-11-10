"""Model railway: scale speed, exhibition fees, faults, sessions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import model_railway as rail
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _layout(store: Store, code: str = "LAY-1", scale: str = "oo") -> Record:
    gauges = {"oo": 16, "n": 9, "o": 32}
    return store.create(
        "rail_layouts",
        {
            "code": code,
            "name": f"Layout {code}",
            "scale": scale,
            "gauge_mm": gauges[scale],
            "frontage_m": 6,
            "length_m": 8,
            "owner_name": "Owner Olive",
        },
    )


def _loco(store: Store, layout_id: int, code: str = "LOCO-1", address: int = 42) -> Record:
    return store.create(
        "rail_locomotives",
        {
            "code": code,
            "name": "City of Truro",
            "layout_id": layout_id,
            "scale": "oo",
            "power_kind": "dcc",
            "decoder_address": address,
            "weight_grams": 450,
        },
    )


def _exhibition(store: Store, capacity: int = 2) -> Record:
    return store.create(
        "rail_exhibitions",
        {
            "title": "Winter Show",
            "starts_at": "2027-02-06T09:00:00Z",
            "ends_at": "2027-02-07T17:00:00Z",
            "venue": "Sports Hall",
            "capacity": capacity,
            "base_fee_cents": 2_000,
        },
    )


def test_scale_speed_gradient_fee_and_power_exact() -> None:
    assert rail.scale_ratio("oo") == 76
    assert rail.scale_ratio("n") == 148
    assert rail.scale_speed_tenths_kmh(300, "oo") == 820
    assert rail.scale_speed_tenths_kmh(100, "n") == 532
    assert rail.scale_speed_tenths_kmh(0, "ho") == 0
    assert rail.gradient_bp(25, 1_000) == 250
    assert rail.gradient_bp(-10, 1_000) == -100
    assert rail.gradient_climbable(40, 1_000) is True
    assert rail.gradient_climbable(50, 1_000) is False
    assert rail.exhibition_fee_cents(2_000, "oo", 6) == 5_900
    assert rail.exhibition_fee_cents(2_000, "n", 6) == 4_400
    assert rail.exhibition_fee_cents(0, "o", 4) == 3_600
    assert rail.power_draw_tenths_watt(4, 500, 150) == 300
    assert rail.derailment_bp(1, 40) == 250
    assert rail.fault_priority_bp("grounded", 5) == 8_500
    assert rail.fault_priority_bp("minor", 200) == 10_000
    assert rail.decoder_address_ok(42, "dcc") is True
    assert rail.decoder_address_ok(0, "dcc") is False
    assert rail.decoder_address_ok(0, "dc") is True
    assert rail.decoder_address_ok(7, "battery") is False
    assert rail.grams_from_kg(Decimal("0.45")) == 450
    quote = rail.quote_railway("oo", 300, 25, 1_000, 6)
    assert quote["speed_tenths_kmh"] == 820
    assert quote["gradient_bp"] == 250
    assert quote["frontage_fee_cents"] == 3_900
    with pytest.raises(ValidationError, match="scale must be"):
        rail.scale_ratio("gauge1")
    with pytest.raises(ValidationError, match="run_mm"):
        rail.gradient_bp(5, 0)
    with pytest.raises(ValidationError, match="frontage_m"):
        rail.exhibition_fee_cents(100, "oo", 0)


def test_layout_gauge_and_loco_scale_and_address_rules(store: Store) -> None:
    with pytest.raises(ValidationError, match="gauge is 16"):
        store.create(
            "rail_layouts",
            {
                "code": "BAD-1",
                "name": "Wrong Gauge",
                "scale": "oo",
                "gauge_mm": 9,
                "frontage_m": 4,
                "length_m": 5,
                "owner_name": "Owner Olive",
            },
        )
    layout = _layout(store)
    loco = _loco(store, int(layout["id"]))
    assert loco["decoder_address"] == 42
    with pytest.raises(ConflictError, match="decoder address already"):
        _loco(store, int(layout["id"]), code="LOCO-2", address=42)
    with pytest.raises(ConflictError, match="does not match layout"):
        store.create(
            "rail_locomotives",
            {
                "code": "LOCO-3",
                "name": "Tiny",
                "layout_id": layout["id"],
                "scale": "n",
                "power_kind": "dc",
                "decoder_address": 0,
                "weight_grams": 80,
            },
        )
    with pytest.raises(ValidationError, match="decoder_address"):
        store.create(
            "rail_locomotives",
            {
                "code": "LOCO-4",
                "name": "No Address",
                "layout_id": layout["id"],
                "scale": "oo",
                "power_kind": "dcc",
                "decoder_address": 0,
                "weight_grams": 300,
            },
        )


def test_exhibition_entry_fee_capacity_and_duplicates(store: Store) -> None:
    layout = _layout(store)
    other = _layout(store, code="LAY-2")
    third = _layout(store, code="LAY-3")
    show = _exhibition(store, capacity=2)
    entry = rail.enter_exhibition(
        store, int(show["id"]), int(layout["id"]), "Operator Ola", "ola@example.org"
    )
    assert entry["fee_cents"] == 5_900
    assert entry["places_left"] == 1
    with pytest.raises(ConflictError, match="already entered"):
        rail.enter_exhibition(
            store, int(show["id"]), int(layout["id"]), "Operator Ola", "ola@example.org"
        )
    confirmed = rail.confirm_entry(store, int(entry["id"]))
    assert confirmed["status"] == "confirmed"
    rail.enter_exhibition(
        store, int(show["id"]), int(other["id"]), "Operator Ben", "ben@example.org"
    )
    with pytest.raises(ConflictError, match="full at 2"):
        rail.enter_exhibition(
            store, int(show["id"]), int(third["id"]), "Operator Cy", "cy@example.org"
        )
    position = rail.exhibition_position(store, int(show["id"]))
    assert position["entered"] == 2
    assert position["places_left"] == 0
    assert position["fees_cents"] == 5_900
    assert position["scales"] == ["oo"]
    withdrawn = rail.withdraw_entry(store, int(entry["id"]))
    assert withdrawn["status"] == "withdrawn"


def test_sessions_derailments_and_layout_position(store: Store) -> None:
    layout = _layout(store)
    _loco(store, int(layout["id"]))
    session = rail.record_session(
        store,
        int(layout["id"]),
        "2027-01-10T10:00:00Z",
        "2027-01-10T16:00:00Z",
        "Operator Ola",
        40,
        1,
    )
    assert session["derailment_bp"] == 250
    assert session["flagged"] == 0
    rough = rail.record_session(
        store,
        int(layout["id"]),
        "2027-01-17T10:00:00Z",
        "2027-01-17T16:00:00Z",
        "Operator Ben",
        10,
        3,
    )
    assert rough["derailment_bp"] == 3_000
    assert rough["flagged"] == 1
    with pytest.raises(ValidationError, match="share must sit inside"):
        rail.record_session(
            store,
            int(layout["id"]),
            "2027-01-24T10:00:00Z",
            "2027-01-24T16:00:00Z",
            "Operator Cy",
            5,
            6,
        )
    position = rail.layout_position(store, int(layout["id"]))
    assert position["locomotives"] == 1
    assert position["sessions"] == 2
    assert position["trains_run"] == 50
    assert position["derailments"] == 4
    assert position["derailment_bp"] == 800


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
