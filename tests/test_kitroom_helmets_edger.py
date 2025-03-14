"""Rental helmets and the ice edger: slack, shell life, corners.

Head circumference slack, liner wash counts, corner pass depth,
blade minutes, and battery charge are asserted exactly, with
permission checks on the sensitive commands of both slices.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import helmet_hire, ice_edger
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_shell_sizing_slack_and_expiry() -> None:
    assert helmet_hire.shell_for(520) == "xs"
    assert helmet_hire.shell_for(521) == "s"
    assert helmet_hire.shell_for(640) == "xl"
    assert helmet_hire.fit_slack_mm(565, "m") == 15
    assert helmet_hire.fit_ok(560, "m") is True
    assert helmet_hire.fit_ok(559, "m") is False
    assert helmet_hire.fit_ok(581, "m") is False
    assert helmet_hire.shell_expires_at("2021-03-01T09:00:00Z") == "2027-03-01T09:00:00Z"
    with pytest.raises(ValidationError, match="head_mm"):
        helmet_hire.shell_for(700)


def test_helmet_hire_impact_retires_and_liner_counts(ctx_factory: Ctx, store: Store) -> None:
    helmet = helmet_hire.add(
        ctx_factory("manager"),
        {"code": "HEL-1", "shell_size": "m", "manufactured_at": "2025-01-01T09:00:00Z"},
    )
    assert helmet["shell_expires_at"] == "2031-01-01T09:00:00Z"
    assert helmet["fits_up_to_mm"] == 580
    with pytest.raises(ConflictError, match="mm slack"):
        helmet_hire.hire_helmet(store, int(helmet["id"]), "Sam", 540, "2027-01-10T18:00:00Z")
    hire = helmet_hire.hire(
        ctx_factory("operator"),
        {
            "helmet_id": str(helmet["id"]),
            "hirer_name": "Sam",
            "head_mm": "570",
            "hired_at": "2027-01-10T18:00:00Z",
        },
    )
    assert hire["fee_cents"] == 500
    assert hire["recommended_shell"] == "m"
    returned = helmet_hire.return_(
        ctx_factory("operator"),
        {"id": str(hire["id"]), "returned_at": "2027-01-10T20:00:00Z", "impact": "false"},
    )
    assert returned["helmet_status"] == "washing"
    washed = helmet_hire.wash_liner(
        store, int(helmet["id"]), "2027-01-11T09:00:00Z", False, "operator-one"
    )
    assert washed["liner_washes_after"] == 1
    assert washed["liner_due"] is False
    second = helmet_hire.hire_helmet(store, int(helmet["id"]), "Jo", 575, "2027-01-12T18:00:00Z")
    hit = helmet_hire.return_helmet(store, int(second["id"]), "2027-01-12T20:00:00Z", True)
    assert hit["helmet_status"] == "retired"
    report = helmet_hire.helmet_summary(store, JAN, MAR)
    assert report["hires"] == 2
    assert report["fees_cents"] == 1000
    assert report["impacts"] == 1
    assert report["fleet_by_status"]["retired"] == 1
    for command in ("helmets add", "helmets summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "helmets size-quote")


def test_aged_shell_and_lost_helmet(ctx_factory: Ctx, store: Store) -> None:
    old = helmet_hire.add_helmet(store, "HEL-OLD", "l", "2020-01-01T09:00:00Z")
    with pytest.raises(ConflictError, match="aged out"):
        helmet_hire.hire_helmet(store, int(old["id"]), "Sam", 600, "2027-01-10T18:00:00Z")
    fresh = helmet_hire.add_helmet(store, "HEL-2", "l", "2026-01-01T09:00:00Z")
    hire = helmet_hire.hire_helmet(store, int(fresh["id"]), "Sam", 600, "2027-01-10T18:00:00Z")
    lost = helmet_hire.mark_lost(store, int(hire["id"]), "2027-01-15T09:00:00Z")
    assert lost["loss_fee_cents"] == 4500
    assert lost["fee_cents"] == 4500


def test_corner_passes_and_verdicts() -> None:
    assert ice_edger.passes_needed(0) == 0
    assert ice_edger.passes_needed(3) == 1
    assert ice_edger.passes_needed(4) == 2
    assert ice_edger.passes_needed(14) == 5
    assert ice_edger.corner_verdict(3) == "flush"
    assert ice_edger.corner_verdict(8) == "due_edging"
    assert ice_edger.corner_verdict(9) == "catches_skates"
    assert ice_edger.blade_remaining_minutes(600) == 0
    assert ice_edger.blade_remaining_minutes(700) == 0


def test_edger_run_blade_charge_and_summary(ctx_factory: Ctx, store: Store) -> None:
    machine = ice_edger.add(ctx_factory("manager"), {"code": "EDG-1", "charge_bps": "9000"})
    survey = ice_edger.survey_corner(
        store, "north_east", 14, "2027-01-10T17:00:00Z", "operator-one"
    )
    assert survey["verdict"] == "catches_skates"
    assert survey["passes_needed"] == 5
    run = ice_edger.run(
        ctx_factory("operator"),
        {
            "edger_id": str(machine["id"]),
            "corner": "north_east",
            "proud_before_mm": "14",
            "passes": "5",
            "minutes": "40",
            "started_at": "2027-01-10T17:30:00Z",
            "operator_name": "operator-one",
        },
    )
    assert run["shaved_mm"] == 14
    assert run["proud_after_mm"] == 0
    assert run["blade_remaining_minutes"] == 560
    stored = store.get("ice_edgers", int(machine["id"]))
    assert stored["charge_bps"] == 8000
    blade = ice_edger.change_blade(
        store, int(machine["id"]), "2027-02-01T09:00:00Z", 7500, "manager-one"
    )
    assert blade["blade_life_minutes"] == 600
    assert store.get("ice_edgers", int(machine["id"]))["blade_used_minutes"] == 0
    report = ice_edger.edger_summary(store, JAN, MAR)
    assert report["runs"] == 1
    assert report["shaved_mm"] == 14
    assert report["dangerous_surveys"] == 1
    assert report["blade_cost_cents"] == 7500
    for command in ("edger add", "edger blade-change", "edger summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "edger machines")


def test_edger_refuses_low_charge_and_spent_blade(store: Store) -> None:
    flat = ice_edger.add_edger(store, "EDG-FLAT", 2000)
    with pytest.raises(ConflictError, match="under a quarter"):
        ice_edger.run_edger(
            store, int(flat["id"]), "south_west", 6, 2, 20, "2027-01-10T17:00:00Z", "op"
        )
    tired = ice_edger.add_edger(store, "EDG-TIRED", 9000)
    store.update("ice_edgers", int(tired["id"]), {"blade_used_minutes": 590})
    with pytest.raises(ConflictError, match="cross its life"):
        ice_edger.run_edger(
            store, int(tired["id"]), "south_west", 6, 2, 20, "2027-01-10T17:00:00Z", "op"
        )
