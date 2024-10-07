"""EV charging: exact energy pricing, overstay, fault gating."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import ev_charging
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def charger(ctx: Ctx) -> Record:
    return ev_charging.add_charger(
        ctx("manager"),
        {"code": "EV-1", "bay": "BAY-4", "connector": "type2", "power_kw_tenths": "220"},
    )


def test_energy_and_overstay_arithmetic() -> None:
    assert ev_charging.energy_charge_cents(105, "standard") == 473  # 472.5 up
    assert ev_charging.energy_charge_cents(100, "peak") == 650
    assert ev_charging.overstay_cents(0) == 0
    assert ev_charging.overstay_cents(1) == 150
    assert ev_charging.overstay_cents(16) == 300
    assert ev_charging.overstay_cents(45) == 450


def test_session_lifecycle_exact_total(ctx_factory: Ctx) -> None:
    row = charger(ctx_factory)
    session = ev_charging.start(
        ctx_factory("operator"),
        {
            "charger_id": str(row["id"]),
            "vehicle_ref": "AB12CDE",
            "started_at": "2027-04-01T10:00:00Z",
            "meter_start_tenths": "1000",
            "tariff": "standard",
        },
    )
    with pytest.raises(ConflictError):
        ev_charging.start(
            ctx_factory("operator"),
            {
                "charger_id": str(row["id"]),
                "vehicle_ref": "XY99ZZZ",
                "started_at": "2027-04-01T10:30:00Z",
                "meter_start_tenths": "1010",
                "tariff": "standard",
            },
        )
    done = ev_charging.end(
        ctx_factory("operator"),
        {
            "id": str(session["id"]),
            "ended_at": "2027-04-01T13:00:00Z",
            "meter_end_tenths": "1105",
            "charge_complete_at": "2027-04-01T12:00:00Z",
        },
    )
    # 10.5 kWh at 45c = 473c; 60 min past complete, 30 grace, 30 over = 300c.
    assert done["energy_cents"] == 473
    assert done["overstay_cents"] == 300
    assert done["total_cents"] == 773
    with pytest.raises(ValidationError, match="exact total 773"):
        ev_charging.pay(
            ctx_factory("operator"),
            {"id": str(session["id"]), "amount_cents": "772", "at": "2027-04-01T13:05:00Z"},
        )
    paid = ev_charging.pay(
        ctx_factory("operator"),
        {"id": str(session["id"]), "amount_cents": "773", "at": "2027-04-01T13:05:00Z"},
    )
    assert paid["status"] == "paid"
    refunded = ev_charging.refund(
        ctx_factory("manager"), {"id": str(session["id"]), "at": "2027-04-02T09:00:00Z"}
    )
    assert refunded["status"] == "refunded"


def test_fault_blocks_sessions(ctx_factory: Ctx) -> None:
    row = charger(ctx_factory)
    fault = ev_charging.report_fault(
        ctx_factory("operator"),
        {
            "charger_id": str(row["id"]),
            "reported_at": "2027-04-01T09:00:00Z",
            "fault": "connector latch broken",
        },
    )
    with pytest.raises(ConflictError, match="is fault"):
        ev_charging.start(
            ctx_factory("operator"),
            {
                "charger_id": str(row["id"]),
                "vehicle_ref": "AB12CDE",
                "started_at": "2027-04-01T10:00:00Z",
                "meter_start_tenths": "1000",
                "tariff": "standard",
            },
        )
    ev_charging.clear_fault(
        ctx_factory("manager"), {"id": str(fault["id"]), "cleared_at": "2027-04-01T15:00:00Z"}
    )
    report = ev_charging.summary(
        ctx_factory("manager"), {"from": "2027-04-01T00:00:00Z", "to": "2027-05-01T00:00:00Z"}
    )
    assert report["chargers_available"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "ev refund")
