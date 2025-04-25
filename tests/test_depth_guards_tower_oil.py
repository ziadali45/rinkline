"""Mouthguards, cooling tower, and compressor oil at exact boundaries.

Thickness floors, deposit arithmetic, cycle counts, blowdown
litres, and oil verdict thresholds are asserted where they flip,
with permission denials on the name-and-money commands.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import compressor_oil, cooling_tower, mouthguards
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_guard_quote_deposit_and_thickness_floors() -> None:
    assert mouthguards.quote_cents("custom_single", False) == 6500
    assert mouthguards.quote_cents("custom_single", True) == 8125
    assert mouthguards.deposit_due_cents(6500) == 2600
    assert mouthguards.fitting_passes("custom_dual", 50) is True
    assert mouthguards.fitting_passes("custom_dual", 49) is False
    assert mouthguards.fitting_passes("boil_and_bite", 30) is True
    with pytest.raises(ValidationError, match="kind must be one of"):
        mouthguards.quote_cents("foam", False)


def test_guard_order_lab_fitting_and_balance(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="deposit_cents must cover"):
        mouthguards.place_order(store, "Sam", "custom_single", "2027-01-05T09:00:00Z", False, 2000)
    order = mouthguards.order(
        ctx_factory("manager"),
        {
            "player_name": "Sam",
            "kind": "custom_single",
            "ordered_at": "2027-01-05T09:00:00Z",
            "rush": "false",
            "deposit_cents": "2600",
        },
    )
    assert order["balance_cents"] == 3900
    oid = int(order["id"])
    with pytest.raises(ConflictError, match="is ordered"):
        mouthguards.dispatch_to_lab(store, oid, "2027-01-06T09:00:00Z", "Dental Lab", 4200)
    mouthguards.take_impression(store, oid, "2027-01-06T10:00:00Z", "medium", "operator-one")
    mouthguards.dispatch_to_lab(store, oid, "2027-01-07T09:00:00Z", "Dental Lab", 4200)
    thin = mouthguards.fit_guard(store, oid, "2027-01-20T09:00:00Z", 38, "operator-one")
    assert thin["passed"] == 0
    assert thin["minimum_tenths_mm"] == 40
    assert store.get("mouthguard_orders", oid)["status"] == "at_lab"
    good = mouthguards.fit_guard(store, oid, "2027-01-27T09:00:00Z", 44, "operator-one")
    assert good["passed"] == 1
    with pytest.raises(ConflictError, match="still owes 3900"):
        mouthguards.collect_guard(store, oid, "2027-01-28T09:00:00Z")
    paid = mouthguards.pay_balance(store, oid, "2027-01-28T10:00:00Z", 3900)
    assert paid["balance_cents"] == 0
    collected = mouthguards.collect_guard(store, oid, "2027-01-28T11:00:00Z")
    assert collected["status"] == "collected"
    report = mouthguards.mouthguard_summary(store, JAN, MAR)
    assert report["quoted_cents"] == 6500
    assert report["lab_cost_cents"] == 4200
    assert report["fittings_failed"] == 1
    assert report["payments_cents"] == 3900
    for command in (
        "mouthguards orders",
        "mouthguards order",
        "mouthguards dispatch",
        "mouthguards pay",
        "mouthguards summary",
    ):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "mouthguards quote")
    require_permission(ctx_factory("operator").actor, "mouthguards fitting")


def test_cycles_blowdown_and_approach() -> None:
    assert cooling_tower.cycles_tenths(1800, 400) == 45
    assert cooling_tower.cycles_tenths(400, 400) == 10
    assert cooling_tower.blowdown_litres(900, 40) == 300
    assert cooling_tower.blowdown_litres(0, 40) == 0
    assert cooling_tower.approach_ok(320, 250) is True
    assert cooling_tower.approach_ok(321, 250) is False
    with pytest.raises(ValidationError, match="must pass 10"):
        cooling_tower.blowdown_litres(900, 10)
    with pytest.raises(ValidationError, match="below makeup"):
        cooling_tower.cycles_tenths(300, 400)


def test_tower_over_cycles_dose_and_clean(ctx_factory: Ctx, store: Store) -> None:
    tower = cooling_tower.commission_tower(store, "CT-1", "open_circuit", 12000, 900)
    tid = int(tower["id"])
    hot = cooling_tower.record_reading(store, tid, "2027-01-10T09:00:00Z", 2400, 400, 320, 250, 800)
    assert hot["cycles_tenths"] == 60
    assert hot["passed"] == 0
    assert store.get("cooling_towers", tid)["status"] == "over_cycled"
    dose = cooling_tower.dose_chemical(store, tid, "2027-01-10T10:00:00Z", "biocide", 2500, 1250)
    assert dose["cost_per_litre_cents"] == 500
    good = cooling_tower.record_reading(
        store, tid, "2027-01-17T09:00:00Z", 1600, 400, 310, 250, 300
    )
    assert good["passed"] == 1
    assert good["approach_tenths_c"] == 60
    assert store.get("cooling_towers", tid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="is in_service"):
        cooling_tower.clean_basin(store, tid, "2027-01-20T09:00:00Z", 40, "CleanCo", 9000)
    cooling_tower.set_tower_status(store, tid, "out_of_service", "2027-01-20T08:00:00Z")
    with pytest.raises(ConflictError, match="is out_of_service"):
        cooling_tower.record_reading(store, tid, "2027-01-21T09:00:00Z", 1600, 400, 310, 250, 0)
    cooling_tower.clean_basin(store, tid, "2027-01-21T10:00:00Z", 40, "CleanCo", 9000)
    cooling_tower.set_tower_status(store, tid, "in_service", "2027-01-22T08:00:00Z")
    report = cooling_tower.tower_summary(store, JAN, MAR)
    assert report["readings_failed"] == 1
    assert report["blowdown_litres"] == 1100
    assert report["chemical_cost_cents"] == 1250
    assert report["sediment_kg"] == 40
    for command in ("coolingtower commission", "coolingtower dose", "coolingtower summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "coolingtower blowdown-quote")


def test_oil_verdict_boundaries() -> None:
    assert compressor_oil.sample_verdict("iso_vg_68", 680, 4, 99) == "pass"
    assert compressor_oil.sample_verdict("iso_vg_68", 750, 4, 99) == "watch"
    assert compressor_oil.sample_verdict("iso_vg_68", 680, 5, 99) == "watch"
    assert compressor_oil.sample_verdict("iso_vg_68", 680, 4, 100) == "watch"
    assert compressor_oil.sample_verdict("iso_vg_68", 680, 10, 0) == "change"
    assert compressor_oil.sample_verdict("iso_vg_68", 680, 0, 200) == "change"
    assert compressor_oil.viscosity_deviation_bps("iso_vg_68", 748) == 1000
    with pytest.raises(ValidationError, match="grade must be one of"):
        compressor_oil.viscosity_deviation_bps("olive", 680)


def test_oil_stock_topup_delivery_and_change(ctx_factory: Ctx, store: Store) -> None:
    stock = compressor_oil.register_stock(store, "OIL-68", "iso_vg_68", 20000)
    sid = int(stock["id"])
    sample = compressor_oil.record_sample(
        store, "COMP-1", "iso_vg_68", "2027-01-10T09:00:00Z", 680, 11, 40, "operator-one"
    )
    assert sample["verdict"] == "change"
    with pytest.raises(ConflictError, match="is iso_vg_68, not iso_vg_46"):
        compressor_oil.top_up(
            store, sid, "COMP-1", "iso_vg_46", "2027-01-11T09:00:00Z", 1000, "operator-one"
        )
    topup = compressor_oil.top_up(
        store, sid, "COMP-1", "iso_vg_68", "2027-01-11T10:00:00Z", 3000, "operator-one"
    )
    assert topup["stock_ml_after"] == 17000
    delivery = compressor_oil.deliver_oil(store, sid, "2027-01-15T09:00:00Z", 10000, 45000)
    assert delivery["stock_ml_after"] == 27000
    assert delivery["cost_per_litre_cents"] == 4500
    change = compressor_oil.change_oil(
        store, sid, "COMP-1", "2027-01-20T09:00:00Z", 14000, 15000, 6000, "OilAway"
    )
    assert change["stock_ml_after"] == 12000
    assert change["shortfall_ml"] == 1000
    report = compressor_oil.oil_summary(store, JAN, MAR)
    assert report["samples_change"] == 1
    assert report["topup_ml"] == 3000
    assert report["delivery_cost_cents"] == 45000
    assert report["disposal_cost_cents"] == 6000
    assert report["stock_ml_on_hand"] == 12000
    for command in ("compressoroil register", "compressoroil change", "compressoroil summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("operator").actor, "compressoroil sample")
