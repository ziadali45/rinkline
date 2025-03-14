"""Heat recovery and water softening: lift, hardness, salt grams.

Net saving after pump electricity, the five-degree lift floor,
pasteurisation peaks, resin capacity litres, breakthrough, and
salt stock arithmetic are asserted at their exact boundaries.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import heat_recovery, water_softener
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_net_saving_and_lift_floor() -> None:
    # 100.0 kWh captured at 9c, 10.0 kWh pump at 28c: 900 - 280.
    assert heat_recovery.net_saving_cents(1000, 100) == 620
    assert heat_recovery.net_saving_cents(0, 0) == 0
    assert heat_recovery.lift_tenths_c(620, 550) == 70
    assert heat_recovery.recovery_counts(600, 550) is True
    assert heat_recovery.recovery_counts(599, 550) is False
    with pytest.raises(ValidationError, match="cannot be negative"):
        heat_recovery.net_saving_cents(-1, 0)


def test_reading_counts_only_with_lift_and_pasteurisation(ctx_factory: Ctx, store: Store) -> None:
    loop = heat_recovery.commission(
        ctx_factory("manager"),
        {
            "code": "HR-1",
            "kind": "desuperheater",
            "gas_cents_per_kwh": "9",
            "pump_cents_per_kwh": "28",
        },
    )
    counted = heat_recovery.record_reading(
        store, int(loop["id"]), "2027-01-10T12:00:00Z", 650, 550, 1000, 100
    )
    assert counted["counted"] == 1
    assert counted["net_saving_cents"] == 620
    assert counted["lift_tenths_c"] == 100
    flat = heat_recovery.record_reading(
        store, int(loop["id"]), "2027-01-11T12:00:00Z", 570, 550, 1000, 100
    )
    assert flat["counted"] == 0
    assert flat["captured_kwh_tenths"] == 0
    assert flat["net_saving_cents"] == 0
    good = heat_recovery.pasteurise_tank(store, "2027-01-12T03:00:00Z", 615, 35, "operator-one")
    assert good["passed"] == 1
    short = heat_recovery.pasteurise_tank(store, "2027-01-19T03:00:00Z", 585, 35, "operator-one")
    assert short["passed"] == 0
    assert short["shortfall_tenths_c"] == 15
    report = heat_recovery.heat_summary(store, JAN, MAR)
    assert report["captured_kwh_tenths"] == 1000
    assert report["net_saving_cents"] == 620
    assert report["pasteurisation_failures"] == 1
    for command in ("heatrecovery commission", "heatrecovery summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "heatrecovery loops")
    require_permission(ctx_factory("operator").actor, "heatrecovery reading")


def test_pump_outweighing_capture_is_refused(store: Store) -> None:
    loop = heat_recovery.commission_loop(store, "HR-2", "oil_cooler", 9, 28)
    with pytest.raises(ConflictError, match="outweighs"):
        heat_recovery.record_reading(
            store, int(loop["id"]), "2027-01-10T12:00:00Z", 650, 550, 10, 1000
        )


def test_resin_capacity_and_removal_bps() -> None:
    assert water_softener.litres_between_regens(9000, 300) == 30_000
    assert water_softener.litres_between_regens(9000, 250) == 36_000
    assert water_softener.removal_bps(300, 15) == 9500
    assert water_softener.removal_bps(300, 300) == 0
    assert water_softener.in_breakthrough(20) is False
    assert water_softener.in_breakthrough(21) is True
    with pytest.raises(ValidationError, match="cannot pass"):
        water_softener.removal_bps(300, 301)


def test_softener_breakthrough_regen_and_salt(ctx_factory: Ctx, store: Store) -> None:
    unit = water_softener.commission(
        ctx_factory("manager"),
        {
            "code": "WS-1",
            "resin": "cation_standard",
            "capacity_grams": "9000",
            "salt_stock_grams": "30000",
        },
    )
    reading = water_softener.record_reading(
        store, int(unit["id"]), "2027-01-10T09:00:00Z", 300, 12, 28000
    )
    assert reading["removal_bps"] == 9600
    assert reading["breakthrough"] is False
    assert reading["litres_between_regens"] == 30_000
    spent = water_softener.record_reading(
        store, int(unit["id"]), "2027-01-20T09:00:00Z", 300, 85, 31000
    )
    assert spent["breakthrough"] is True
    assert store.get("water_softeners", int(unit["id"]))["status"] == "breakthrough"
    regen = water_softener.regenerate(
        store, int(unit["id"]), "2027-01-20T12:00:00Z", "operator-one"
    )
    assert regen["salt_grams"] == 4500
    assert regen["salt_stock_grams_after"] == 25500
    assert regen["salt_low"] is False
    assert store.get("water_softeners", int(unit["id"]))["status"] == "in_service"
    delivery = water_softener.deliver_salt(store, int(unit["id"]), "2027-01-25T09:00:00Z", 25, 1875)
    assert delivery["salt_stock_grams_after"] == 50500
    assert delivery["cost_per_kg_cents"] == 75
    report = water_softener.softener_summary(store, JAN, MAR)
    assert report["breakthrough_readings"] == 1
    assert report["salt_used_grams"] == 4500
    assert report["salt_cost_cents"] == 1875
    for command in ("softener commission", "softener salt-deliver", "softener summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("operator").actor, "softener regenerate")


def test_regen_refused_without_salt(store: Store) -> None:
    unit = water_softener.commission_softener(store, "WS-2", "cation_fine_mesh", 5000, 1000)
    with pytest.raises(ConflictError, match="salt stock cannot cover"):
        water_softener.regenerate(store, int(unit["id"]), "2027-01-20T12:00:00Z", "operator-one")
