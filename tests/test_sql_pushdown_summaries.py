"""SQL pushdown equivalence: battery, archives, asbestos summaries.

These summaries used to load whole tables (units, dispatches,
archive items, the asbestos register) and fold them in Python.
The tests pin the exact figures the old folding produced —
empty register, window boundaries, removed/void rows, and the
health-floor edge included — against the SQL aggregates.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from rinkline import asbestos, battery_storage
from rinkline.archives_services import archives_summary
from rinkline.commands import Context
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
WINDOW = {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}


def _unit(store: Store, code: str, charge: int, health: int) -> int:
    row = store.add(
        "battery_units",
        code=code,
        chemistry="lfp",
        capacity_tenths=1_000,
        charge_tenths=charge,
        health_pct=health,
    )
    return int(row["id"])


def test_battery_summary_sql_aggregates_empty_and_seeded(store: Store, ctx_factory: Ctx) -> None:
    empty = battery_storage.summary(ctx_factory("manager"), dict(WINDOW))
    assert empty == {
        "units": 0,
        "stored_kwh_tenths": 0,
        "capacity_kwh_tenths": 0,
        "cycles": 0,
        "efficiency_bps": 0,
        "saving_cents": 0,
        "dispatches_delivered": 0,
        "dispatches_short": 0,
        "units_under_health_floor": 0,
    }
    healthy = _unit(store, "BAT-A", 800, 70)  # at the floor: not under it
    tired = _unit(store, "BAT-B", 300, 90)  # dropped under the floor below
    for unit_id, started, energy_in, energy_out, saving in (
        (healthy, "2027-01-01T00:00:00Z", 1_000, 880, 500),  # window start: in
        (tired, "2027-01-20T00:00:00Z", 500, 400, 200),
        (healthy, "2027-02-01T00:00:00Z", 9_999, 9_999, 9_999),  # window end: out
    ):
        store.add(
            "battery_cycles",
            unit_id=unit_id,
            started_at=started,
            ended_at=started,
            energy_in_tenths=energy_in,
            energy_out_tenths=energy_out,
            saving_cents=saving,
        )
    for unit_id, promised, delivered in ((healthy, 600, 600), (tired, 200, 150)):
        dispatch = store.add(
            "battery_dispatches",
            unit_id=unit_id,
            starts_at="2027-01-10T17:00:00Z",
            ends_at="2027-01-10T19:00:00Z",
            promised_tenths=promised,
        )
        store.transition(
            "battery_dispatches",
            int(dispatch["id"]),
            "delivered" if delivered >= promised else "short",
            {"delivered_tenths": delivered},
        )
    # Health slips under the floor after the dispatch is booked:
    # a unit already under it could not have taken the dispatch.
    store.patch("battery_units", tired, health_pct=69)
    report = battery_storage.summary(ctx_factory("manager"), dict(WINDOW))
    assert report["units"] == 2
    assert report["stored_kwh_tenths"] == 1_100
    assert report["capacity_kwh_tenths"] == 2_000
    assert report["cycles"] == 2
    assert report["efficiency_bps"] == 1_280 * 10_000 // 1_500
    assert report["saving_cents"] == 700
    assert (report["dispatches_delivered"], report["dispatches_short"]) == (1, 1)
    assert report["units_under_health_floor"] == 1


def test_archives_summary_sql_aggregates_empty_and_seeded(store: Store) -> None:
    empty = archives_summary(store, JAN, FEB)
    assert empty["items"] == 0
    assert empty["by_format"]["programme"] == 0
    assert empty["storage_breaches"] == 0
    item = store.create(
        "archive_items",
        {
            "title": "1952 championship programme",
            "item_format": "programme",
            "year": 1952,
            "pages": 40,
            "provenance": "Donated by the captain's family, 1998",
            "storage_box": "BOX-12",
        },
    )
    store.create(
        "archive_items",
        {
            "title": "Team photograph, 1960",
            "item_format": "photograph",
            "year": 1960,
            "pages": 1,
            "provenance": "Clubhouse attic find",
            "storage_box": "BOX-13",
        },
    )
    store.transition("archive_items", int(item["id"]), "on_loan")
    store.create(
        "archive_scans",
        {
            "item_id": int(item["id"]),
            "scanned_at": "2027-01-10T09:00:00Z",
            "pages_scanned": 25,
            "cost_cents": 1_500,
            "operator_name": "operator-one",
        },
    )
    for read_at, temp, humidity in (
        ("2027-01-12T09:00:00Z", 180, 45),  # clean reading
        ("2027-01-13T09:00:00Z", 215, 62),  # warm+damp breach
        ("2027-02-01T00:00:00Z", 215, 62),  # window end: excluded
    ):
        store.create(
            "archive_storage_readings",
            {
                "read_at": read_at,
                "store_room": "archive room",
                "temp_tenths_c": temp,
                "humidity_pct": humidity,
            },
        )
    report = archives_summary(store, JAN, FEB)
    assert report["items"] == 2
    assert report["by_format"]["programme"] == 1
    assert report["by_format"]["photograph"] == 1
    assert report["by_format"]["film"] == 0
    assert report["on_loan"] == 1
    assert (report["pages_scanned"], report["scan_cost_cents"]) == (25, 1_500)
    assert (report["storage_readings"], report["storage_breaches"]) == (2, 1)


def _material(store: Store, location: str, kind: str, condition: str, access: str) -> int:
    row = store.add(
        "asbestos_materials",
        location=location,
        material_type=kind,
        extent_m2_tenths=100,
        condition=condition,
        accessibility=access,
        identified_at="2027-01-10T09:00:00Z",
        next_inspection_at="2027-07-10T09:00:00Z",
    )
    return int(row["id"])


def test_asbestos_summary_and_due_sql_pushdown(store: Store, ctx_factory: Ctx) -> None:
    empty = asbestos.summary(ctx_factory("manager"), dict(WINDOW))
    assert empty["materials"] == 0
    assert (empty["high_risk"], empty["medium_risk"], empty["low_risk"]) == (0, 0, 0)
    assert asbestos.due(ctx_factory("manager"), {"at": "2027-08-01T00:00:00Z"}) == []
    # insulating_board(4) + damaged(4) + routine(3) = 11: high.
    high = _material(store, "plant room ceiling", "insulating_board", "damaged", "routine")
    # cement(2) + fair(2) + occasional(2) = 6: low, same combo twice.
    _material(store, "store wall", "cement", "fair", "occasional")
    _material(store, "store floor", "cement", "fair", "occasional")
    # lagging(5) + good(1) + sealed(1) = 7: medium, then removed.
    gone = _material(store, "old pipe run", "lagging", "severely_damaged", "public")
    store.transition("asbestos_materials", gone, "removed")
    store.add(
        "asbestos_removals",
        material_id=gone,
        removed_at="2027-01-15T09:00:00Z",
        contractor_ref="LIC-441",
        waste_note_ref="WN-9",
        cost_cents=250_000,
    )
    report = asbestos.summary(ctx_factory("manager"), dict(WINDOW))
    assert (report["materials"], report["live"], report["removed"]) == (4, 3, 1)
    assert (report["high_risk"], report["medium_risk"], report["low_risk"]) == (1, 0, 2)
    assert report["damaged"] == 1  # the removed severe row does not count
    assert report["removal_cost_cents"] == 250_000
    due = asbestos.due(ctx_factory("manager"), {"at": "2027-08-01T00:00:00Z"})
    assert [row["id"] for row in due] == [high, high + 1, high + 2]
    assert due[0]["risk_band"] == "high"
    assert due[0]["days_overdue"] == 21
    # At the inspection stamp itself nothing is past due yet.
    assert asbestos.due(ctx_factory("manager"), {"at": "2027-07-10T09:00:00Z"}) == []
