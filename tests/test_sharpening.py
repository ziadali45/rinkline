"""Sharpening: quote, hollow tolerance, guarantee rework.

Split from the grouped unimported-slices suite so each slice
reads in its own file; assertions are unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import sharpening
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAY = datetime(2027, 5, 1, tzinfo=UTC)


def test_sharpening_quote_surcharge_and_promise() -> None:
    assert sharpening.quote_cents("hockey", "standard") == 1_200
    assert sharpening.quote_cents("figure", "express") == 2_200
    assert sharpening.quote_cents("goalie", "profile") == 3_800
    assert sharpening.promised_for("express", "2027-02-01T09:00:00Z") == "2027-02-01T13:00:00Z"
    with pytest.raises(ValidationError, match="unknown"):
        sharpening.quote_cents("hockey", "overnight")


def test_measurement_tolerances_are_exact() -> None:
    assert sharpening.measurement_result(100, 110, 900, 2) == "pass"
    assert sharpening.measurement_result(100, 111, 900, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 799, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 1001, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 900, 3) == "fail"


def _order(store: Store, skate_type: str = "hockey", hollow: int = 100) -> Record:
    return store.create(
        "sharpening_orders",
        {
            "customer_name": "Casey Customer",
            "skate_type": skate_type,
            "hollow_radius_tenths_mm": hollow,
            "service": "standard",
            "deposit_cents": 500,
            "received_at": "2027-02-01T09:00:00Z",
            "notes": "",
        },
    )


def test_goalie_hollow_and_deposit_rules(store: Store) -> None:
    with pytest.raises(ValidationError, match="goalie hollow"):
        _order(store, "goalie", 90)
    order = _order(store)
    assert order["price_cents"] == 1_200
    assert order["promised_at"] == "2027-02-03T09:00:00Z"
    assert sharpening.refund_for(order) == 500
    with pytest.raises(ValidationError, match="may not pass the price"):
        store.create(
            "sharpening_orders",
            {
                "customer_name": "Big Deposit",
                "skate_type": "hockey",
                "hollow_radius_tenths_mm": 100,
                "service": "standard",
                "deposit_cents": 1_201,
                "received_at": "2027-02-01T09:00:00Z",
                "notes": "",
            },
        )


def test_measure_then_free_rework_inside_guarantee(store: Store) -> None:
    order = _order(store)
    oid = int(order["id"])
    with pytest.raises(ConflictError, match="nothing to measure"):
        sharpening.measure_blade(store, oid, "2027-02-01T10:00:00Z", "Tech One", 100, 900, 0)
    store.transition("sharpening_orders", oid, "in_progress")
    measured = sharpening.measure_blade(store, oid, "2027-02-01T12:00:00Z", "Tech One", 115, 900, 0)
    assert measured["result"] == "fail"
    store.transition("sharpening_orders", oid, "ready", {"ready_at": "2027-02-02T09:00:00Z"})
    rework = sharpening.report_rework(store, oid, "2027-02-08T09:00:00Z", "wrong_hollow")
    assert rework["charge_cents"] == 0
    assert rework["redo_due_at"] == "2027-02-09T09:00:00Z"
    with pytest.raises(ConflictError, match="already has open rework"):
        sharpening.report_rework(store, oid, "2027-02-08T10:00:00Z", "burrs")
    done = sharpening.complete_rework(
        store, int(rework["id"]), datetime(2027, 2, 9, 10, tzinfo=UTC)
    )
    assert done["status"] == "done"
    assert done["late"] is True
    summary = sharpening.quality_summary(store, JAN, MAY)
    assert summary["measurements"] == 1
    assert summary["failed"] == 1
    assert summary["rework_open"] == 0


def test_rework_after_guarantee_is_a_new_order(store: Store) -> None:
    order = _order(store)
    oid = int(order["id"])
    store.transition("sharpening_orders", oid, "in_progress")
    store.transition("sharpening_orders", oid, "ready", {"ready_at": "2027-02-02T09:00:00Z"})
    with pytest.raises(ConflictError, match="guarantee is 7 days"):
        sharpening.report_rework(store, oid, "2027-02-10T09:00:00Z", "uneven_edges")
