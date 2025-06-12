"""Site slices that had no tests: archives, lightning, standby
generator, shielding glass, and bench gates.

Storage bands, earth resistance, load-test pass marks, crack
verdicts, and latch throw are pinned at their flip points, with
the status each verdict forces in the same transaction.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import archives, bench_gates, lightning, shielding_glass, standby_generator
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_archive_scan_prices_and_storage_bands() -> None:
    assert archives.scan_cost_cents("photograph", 10) == 1200
    assert archives.scan_cost_cents("film", 3) == 1500
    assert archives.scan_cost_cents("programme", 40) == 2400
    with pytest.raises(ValidationError, match="unknown archive format"):
        archives.scan_cost_cents("scroll", 1)
    with pytest.raises(ValidationError, match="pages must be at least 1"):
        archives.scan_cost_cents("poster", 0)
    # Band edges themselves are inside: 16.0-20.0 C, 35-55% humidity.
    assert archives.storage_breach(160, 35) == "none"
    assert archives.storage_breach(200, 55) == "none"
    assert archives.storage_breach(159, 45) == "cold"
    assert archives.storage_breach(201, 45) == "warm"
    assert archives.storage_breach(180, 34) == "dry"
    assert archives.storage_breach(210, 60) == "warm+damp"


def _archive_item(store: Store) -> Record:
    return store.create(
        "archive_items",
        {
            "title": "1952 championship programme",
            "item_format": "programme",
            "year": 1952,
            "pages": 40,
            "provenance": "Donated by the captain's family, 1998",
            "donor_name": "Family Hart",
            "storage_box": "BOX-12",
            "insurance_value_cents": 250_000,
        },
    )


def test_archive_provenance_scan_batches_and_position(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="provenance must not be blank"):
        store.create(
            "archive_items",
            {
                "title": "Mystery puck",
                "item_format": "other",
                "year": 1970,
                "pages": 1,
                "provenance": "  ",
                "storage_box": "BOX-99",
            },
        )
    item = _archive_item(store)
    iid = int(item["id"])
    with pytest.raises(ValidationError, match="batch claims 41 pages; the item holds 40"):
        store.create(
            "archive_scans",
            {
                "item_id": iid,
                "scanned_at": "2027-01-10T09:00:00Z",
                "pages_scanned": 41,
                "cost_cents": 2460,
                "operator_name": "operator-one",
            },
        )
    with pytest.raises(ValidationError, match="cost_cents must be the format-computed 1500"):
        store.create(
            "archive_scans",
            {
                "item_id": iid,
                "scanned_at": "2027-01-10T09:00:00Z",
                "pages_scanned": 25,
                "cost_cents": 1400,
                "operator_name": "operator-one",
            },
        )
    store.create(
        "archive_scans",
        {
            "item_id": iid,
            "scanned_at": "2027-01-10T09:00:00Z",
            "pages_scanned": 25,
            "cost_cents": 1500,
            "operator_name": "operator-one",
        },
    )
    position = archives.digitisation_position(store, iid)
    assert position["pages_scanned"] == 25
    assert position["complete"] is False
    assert position["scan_cost_cents"] == 1500
    assert position["remaining_cost_cents"] == 900  # 15 pages at 60 cents
    store.create(
        "archive_scans",
        {
            "item_id": iid,
            "scanned_at": "2027-01-11T09:00:00Z",
            "pages_scanned": 15,
            "cost_cents": 900,
            "operator_name": "operator-one",
        },
    )
    done = archives.digitisation_position(store, iid)
    assert done["complete"] is True
    assert done["remaining_cost_cents"] == 0
    reading = store.create(
        "archive_storage_readings",
        {
            "read_at": "2027-01-12T09:00:00Z",
            "store_room": "archive room",
            "temp_tenths_c": 215,
            "humidity_pct": 62,
        },
    )
    assert reading["breach"] == "warm+damp"
    summary = archives.archives_summary(store, JAN, FEB)
    assert summary["pages_scanned"] == 40
    assert summary["scan_cost_cents"] == 2400
    assert summary["storage_breaches"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "archives items")
    require_permission(ctx_factory("viewer").actor, "archives catalogue")


def test_archive_loan_window_insurance_and_late_return(store: Store) -> None:
    item = _archive_item(store)
    iid = int(item["id"])
    with pytest.raises(ValidationError, match="loans run 1-180 days"):
        archives.lend_item(
            store,
            iid,
            "City Museum",
            "Winter Games",
            "2027-01-10T09:00:00Z",
            "2027-07-20T09:00:00Z",
        )
    loan = archives.lend_item(
        store,
        iid,
        "City Museum",
        "Winter Games",
        "2027-01-10T09:00:00Z",
        "2027-04-10T09:00:00Z",
    )
    assert loan["insurance_value_cents"] == 250_000  # carried from the item
    assert store.get("archive_items", iid)["status"] == "on_loan"
    with pytest.raises(ConflictError, match="is on_loan, not stored"):
        archives.lend_item(
            store, iid, "Other Museum", "Retro", "2027-01-11T09:00:00Z", "2027-02-11T09:00:00Z"
        )
    with pytest.raises(ValidationError, match="cannot precede taken_at"):
        archives.return_item(store, int(loan["id"]), "2027-01-09T09:00:00Z")
    returned = archives.return_item(store, int(loan["id"]), "2027-04-15T09:00:00Z")
    assert returned["days_late"] == 5
    assert store.get("archive_items", iid)["status"] == "stored"


def test_lightning_earth_area_and_surge_boundaries() -> None:
    assert lightning.earth_passes(100) is True
    assert lightning.earth_passes(101) is False
    # Pi r squared with pi as 3.1416: 45 m guards 6361 whole m2.
    assert lightning.protected_area_m2(45) == 6361
    assert lightning.protected_area_m2(20) == 1256
    with pytest.raises(ValidationError, match="radius_m must be one of"):
        lightning.protected_area_m2(25)
    assert lightning.surge_survives(50, 50) is True
    assert lightning.surge_survives(50, 51) is False
    with pytest.raises(ValidationError, match="rating_ka must be one of"):
        lightning.surge_survives(75, 10)


def test_lightning_failed_earth_strike_and_repair_cycle(ctx_factory: Ctx, store: Store) -> None:
    terminal = lightning.add_terminal(store, "LT-1", "main_hall", 45)
    tid = int(terminal["id"])
    failed = lightning.test_earth(store, tid, "2027-01-10T09:00:00Z", 140, "Tester Tess")
    assert failed["passed"] == 0
    assert failed["limit_tenths_ohm"] == 100
    assert store.get("lightning_terminals", tid)["status"] == "inspection_due"
    passed = lightning.test_earth(store, tid, "2027-01-12T09:00:00Z", 85, "Tester Tess")
    assert passed["passed"] == 1
    assert store.get("lightning_terminals", tid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="counter must move forward"):
        lightning.record_strike(store, tid, "2027-01-15T03:00:00Z", 0, 50, 30)
    strike = lightning.record_strike(store, tid, "2027-01-15T03:00:00Z", 2, 50, 30)
    assert strike["new_strikes"] == 2
    assert strike["surge_survived"] is True
    assert store.get("lightning_terminals", tid)["status"] == "inspection_due"
    inspected = lightning.inspect_strike(store, int(strike["id"]), "2027-01-15T09:00:00Z")
    assert inspected["terminal_status"] == "in_service"
    # A strike past the surge rating damages the terminal outright.
    big = lightning.record_strike(store, tid, "2027-01-20T03:00:00Z", 3, 50, 80)
    assert big["surge_survived"] is False
    assert store.get("lightning_terminals", tid)["status"] == "damaged"
    lightning.record_repair(store, tid, "2027-01-21T09:00:00Z", "New surge unit", 45_000)
    assert store.get("lightning_terminals", tid)["status"] == "in_service"
    summary = lightning.lightning_summary(store, JAN, FEB)
    assert summary["earth_tests"] == 2
    assert summary["earth_failures"] == 1
    assert summary["strikes"] == 2
    assert summary["strikes_uninspected"] == 1
    assert summary["repair_cost_cents"] == 45_000
    assert summary["total_strike_counter"] == 3
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "lightning repair")
    require_permission(ctx_factory("viewer").actor, "lightning terminals")


def test_generator_load_runtime_and_fuel_arithmetic() -> None:
    assert standby_generator.load_bps(200, 150) == 7500
    assert standby_generator.test_passes(200, 150, 30) is True
    assert standby_generator.test_passes(200, 149, 30) is False
    assert standby_generator.test_passes(200, 200, 29) is False
    # 400 litres at 25.0 litres an hour is sixteen hours exactly.
    assert standby_generator.runtime_minutes(400, 250) == 960
    assert standby_generator.runtime_minutes(0, 250) == 0
    with pytest.raises(ValidationError, match="must be positive"):
        standby_generator.runtime_minutes(400, 0)


def test_generator_failed_test_faults_and_hours_never_reverse(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ValidationError, match="passes tank capacity"):
        standby_generator.register_generator(store, "GEN-1", 200, "diesel", 500, 501, 250)
    gen = standby_generator.register_generator(store, "GEN-1", 200, "diesel", 500, 400, 250)
    gid = int(gen["id"])
    assert gen["runtime_minutes"] == 960
    weak = standby_generator.load_test(
        store, gid, "2027-01-10T09:00:00Z", 100, 30, 120, "operator-one"
    )
    assert weak["passed"] == 0
    assert weak["load_bps"] == 5000
    assert weak["generator_status"] == "faulted"
    with pytest.raises(ConflictError, match="meter does not run backwards"):
        standby_generator.load_test(
            store, gid, "2027-01-11T09:00:00Z", 180, 30, 119, "operator-one"
        )
    strong = standby_generator.load_test(
        store, gid, "2027-01-11T09:00:00Z", 180, 45, 121, "operator-one"
    )
    assert strong["passed"] == 1
    assert strong["generator_status"] == "ready"
    with pytest.raises(ConflictError, match="past the 500 litre tank"):
        standby_generator.deliver_fuel(store, gid, "2027-01-12T09:00:00Z", 101, 15_000, "FuelCo")
    delivery = standby_generator.deliver_fuel(
        store, gid, "2027-01-12T09:00:00Z", 100, 15_000, "FuelCo"
    )
    assert delivery["fuel_litres"] == 500
    assert delivery["runtime_minutes"] == 1200
    service = standby_generator.service_generator(
        store, gid, "2027-01-13T09:00:00Z", 125, "Oil and filters", 32_000
    )
    assert service["next_service_hours"] == 375
    position = standby_generator.generator_position(store, gid)
    assert position["running_hours"] == 125
    assert position["latest_test_passed"] == 1
    summary = standby_generator.generator_summary(store, JAN, FEB)
    assert summary["load_tests"] == 2
    assert summary["load_tests_failed"] == 1
    assert summary["fuel_cost_cents"] == 15_000
    assert summary["service_cost_cents"] == 32_000
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "generator fuel")
    require_permission(ctx_factory("viewer").actor, "generator sets")


def test_shielding_crack_verdicts_and_replacement_price() -> None:
    assert shielding_glass.crack_verdict(0, False) == "sound"
    assert shielding_glass.crack_verdict(150, False) == "monitor"
    assert shielding_glass.crack_verdict(151, False) == "replace"
    assert shielding_glass.crack_verdict(10, True) == "replace"
    # 24.5 m2 at 18500 cents a metre.
    assert shielding_glass.replacement_cost_cents(245) == 453_250
    assert shielding_glass.match_rated(12) is True
    assert shielding_glass.match_rated(11) is False


def test_shielding_monitor_replace_fit_and_no_repass(ctx_factory: Ctx, store: Store) -> None:
    panel = shielding_glass.register_panel(
        store, "GL-1", "goal_end", 15, 245, "2026-09-01T09:00:00Z"
    )
    pid = int(panel["id"])
    assert panel["match_rated"] is True
    assert panel["replacement_cost_cents"] == 453_250
    with pytest.raises(ValidationError, match="needs an explicit recheck_at"):
        shielding_glass.inspect_panel(
            store, pid, "2027-01-10T09:00:00Z", "Inspector Ina", 80, False, 5, None
        )
    monitored = shielding_glass.inspect_panel(
        store,
        pid,
        "2027-01-10T09:00:00Z",
        "Inspector Ina",
        80,
        False,
        45,
        "2027-02-10T09:00:00Z",
    )
    assert monitored["verdict"] == "monitor"
    assert monitored["panel_status"] == "monitored"
    assert monitored["scratch_over_limit"] is True
    position = shielding_glass.panel_position(store, pid)
    assert position["latest_verdict"] == "monitor"
    assert position["recheck_at"] == "2027-02-10T09:00:00Z"
    shielding_glass.clean_panel(store, pid, "2027-01-11T09:00:00Z", "operator-one", "water", 20)
    cracked = shielding_glass.inspect_panel(
        store, pid, "2027-02-10T09:00:00Z", "Inspector Ina", 200, False, 45, None
    )
    assert cracked["panel_status"] == "out_of_service"
    with pytest.raises(ConflictError, match="never re-passed"):
        shielding_glass.inspect_panel(
            store, pid, "2027-02-11T09:00:00Z", "Inspector Ina", 0, False, 0, None
        )
    order = shielding_glass.order_replacement(store, pid, "2027-02-12T09:00:00Z", "GlassCo")
    assert order["quoted_cents"] == 453_250
    with pytest.raises(ValidationError, match="before ordered_at"):
        shielding_glass.fit_replacement(store, int(order["id"]), "2027-02-11T09:00:00Z")
    shielding_glass.fit_replacement(store, int(order["id"]), "2027-02-20T09:00:00Z")
    assert store.get("shielding_panels", pid)["status"] == "replaced"
    summary = shielding_glass.glass_summary(store, JAN, datetime(2027, 3, 1, tzinfo=UTC))
    assert summary["inspections"] == 2
    assert summary["monitored"] == 1
    assert summary["replace_verdicts"] == 1
    assert summary["cleaning_minutes"] == 20
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "shielding order")
    require_permission(ctx_factory("viewer").actor, "shielding position")


def test_bench_latch_grease_and_bottle_arithmetic() -> None:
    assert bench_gates.latch_ok(8) is True
    assert bench_gates.latch_ok(7) is False
    with pytest.raises(ValidationError, match="between 0 and 60"):
        bench_gates.latch_ok(61)
    assert bench_gates.grease_due_at("2027-01-01T09:00:00Z") == "2027-04-01T09:00:00Z"
    assert bench_gates.bottles_missing(25, 20) == 5
    with pytest.raises(ValidationError, match="present cannot pass slots"):
        bench_gates.bottles_missing(25, 26)


def test_bench_gate_chains_allocation_capacity_and_grease_due(
    ctx_factory: Ctx, store: Store
) -> None:
    bench = bench_gates.add_bench(store, "BENCH-H", "home", 20, 25, "2026-10-01T09:00:00Z")
    bid = int(bench["id"])
    assert bench["grease_due_at"] == "2026-12-30T09:00:00Z"
    overdue = bench_gates.grease_overdue(store, datetime(2027, 1, 10, tzinfo=UTC))
    assert overdue == [
        {"code": "BENCH-H", "grease_due_at": "2026-12-30T09:00:00Z", "days_overdue": 10}
    ]
    greased = bench_gates.grease_hinges(store, bid, "2027-01-10T09:00:00Z")
    assert greased["grease_due_at"] == "2027-04-10T09:00:00Z"
    failed = bench_gates.check_gate(store, bid, "2027-01-16T18:00:00Z", 5, "Checker Cyd")
    assert failed["passed"] == 0
    assert store.get("team_benches", bid)["status"] == "gate_chained"
    with pytest.raises(ConflictError, match="is gate_chained"):
        bench_gates.allocate_bench(store, bid, "Derby", 18, 20, "2027-01-16T18:30:00Z")
    bench_gates.record_repair(store, bid, "2027-01-16T18:40:00Z", "New latch", 8_500)
    assert store.get("team_benches", bid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="roster 21 passes bench BENCH-H capacity 20"):
        bench_gates.allocate_bench(store, bid, "Derby", 21, 20, "2027-01-16T18:45:00Z")
    allocated = bench_gates.allocate_bench(store, bid, "Derby", 18, 20, "2027-01-16T18:45:00Z")
    assert allocated["seats_spare"] == 2
    assert allocated["bottles_missing"] == 5
    passed = bench_gates.check_gate(store, bid, "2027-01-17T18:00:00Z", 12, "Checker Cyd")
    assert passed["passed"] == 1
    summary = bench_gates.bench_summary(store, JAN, FEB)
    assert summary["gate_checks"] == 2
    assert summary["gate_failures"] == 1
    assert summary["players_seated"] == 18
    assert summary["repair_cost_cents"] == 8_500
    assert summary["gates_chained"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "benches repair")
    require_permission(ctx_factory("viewer").actor, "benches list")
