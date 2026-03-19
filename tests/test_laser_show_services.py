"""Laser shows: exclusion bands, calibration, tickets, effects (services half)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import laser_show as laser
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store
from test_laser_show_domain import _book, _projector, _show

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_safety_check_verdict_computed(store: Store) -> None:
    projector = _projector(store, power=300)
    show = _show(store, int(projector["id"]))
    short = laser.record_safety_check(
        store, int(show["id"]), "2027-02-20T18:00:00Z", "Checker Cleo", 8
    )
    assert short["passed"] == 0
    assert short["exclusion_needed_metres"] == 10
    enough = laser.record_safety_check(
        store, int(show["id"]), "2027-02-20T18:15:00Z", "Checker Cleo", 12
    )
    assert enough["passed"] == 1
    with pytest.raises(ValidationError, match="passed must be the computed 0"):
        store.create(
            "laser_safety_checks",
            {
                "show_id": show["id"],
                "checked_at": "2027-02-20T18:30:00Z",
                "checker_name": "Checker Cleo",
                "exclusion_metres": 8,
                "passed": 1,
            },
        )


def test_safety_check_before_show_only(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    with pytest.raises(ValidationError, match="before the show starts"):
        laser.record_safety_check(
            store, int(show["id"]), "2027-02-20T19:05:00Z", "Checker Cleo", 12
        )


def test_confirm_needs_passing_safety_check(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    with pytest.raises(ConflictError, match="no passing safety check"):
        laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")
    laser.record_safety_check(store, int(show["id"]), "2027-02-20T18:00:00Z", "Cleo", 8)
    with pytest.raises(ConflictError, match="no passing safety check"):
        laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")
    laser.record_safety_check(store, int(show["id"]), "2027-02-20T18:15:00Z", "Cleo", 12)
    confirmed = laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")
    assert confirmed["status"] == "confirmed"
    assert confirmed["calibration_valid_until"] == "2027-04-20T09:00:00Z"


def test_confirm_needs_fresh_calibration(store: Store) -> None:
    projector = _projector(store, calibrated="2026-10-01T09:00:00Z")
    show = _show(store, int(projector["id"]))
    laser.record_safety_check(store, int(show["id"]), "2027-02-20T18:00:00Z", "Cleo", 12)
    with pytest.raises(ConflictError, match="calibration lapses 2026-12-30"):
        laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")


def test_pyro_only_for_confirmed_show(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    with pytest.raises(ConflictError, match="pyro is loaded only"):
        store.create(
            "laser_effects",
            {
                "show_id": show["id"],
                "kind": "pyro",
                "quantity_grams": 500,
                "cost_cents": 8_000,
                "used_at": "2027-02-20T19:10:00Z",
            },
        )
    fog = store.create(
        "laser_effects",
        {
            "show_id": show["id"],
            "kind": "fog",
            "quantity_grams": 2_000,
            "cost_cents": 3_000,
            "used_at": "2027-02-20T19:10:00Z",
        },
    )
    assert fog["status"] == "recorded"
    laser.record_safety_check(store, int(show["id"]), "2027-02-20T18:00:00Z", "Cleo", 12)
    laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")
    pyro = store.create(
        "laser_effects",
        {
            "show_id": show["id"],
            "kind": "pyro",
            "quantity_grams": 500,
            "cost_cents": 8_000,
            "used_at": "2027-02-20T19:10:00Z",
        },
    )
    assert pyro["kind"] == "pyro"


def test_cancel_ticket_and_show_refunds(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    first = _book(store, int(show["id"]), seats=4)
    second = _book(store, int(show["id"]), seats=2)
    cancelled = laser.cancel_ticket(store, int(first["id"]), "2027-02-18T19:00:00Z", False)
    assert cancelled["refunded_cents"] == 2_400
    assert cancelled["kept_cents"] == 2_400
    venue = laser.cancel_show(store, int(show["id"]), "2027-02-19T19:00:00Z")
    assert venue["status"] == "cancelled"
    assert venue["refunded_cents"] == 2_400
    row = store.get("laser_tickets", int(second["id"]))
    assert row["status"] == "cancelled"
    assert row["refunded_cents"] == 2_400


def test_calibration_due_list(store: Store) -> None:
    _projector(store, label="Old beam", calibrated="2026-10-01T09:00:00Z")
    _projector(store, label="Fresh beam", calibrated="2027-01-20T09:00:00Z")
    rows = laser.calibration_due_list(store, datetime(2027, 1, 15, 9, tzinfo=UTC))
    assert len(rows) == 1
    assert rows[0]["label"] == "Old beam"
    assert rows[0]["valid_until"] == "2026-12-30T09:00:00Z"
    assert rows[0]["days_overdue"] == 16


def test_show_position_and_summary(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]), capacity=50)
    _book(store, int(show["id"]), seats=10)
    laser.record_safety_check(store, int(show["id"]), "2027-02-20T18:00:00Z", "Cleo", 12)
    laser.confirm_show(store, int(show["id"]), "2027-02-20T18:30:00Z")
    store.create(
        "laser_effects",
        {
            "show_id": show["id"],
            "kind": "fog",
            "quantity_grams": 2_000,
            "cost_cents": 3_000,
            "used_at": "2027-02-20T19:10:00Z",
        },
    )
    position = laser.show_position(store, int(show["id"]))
    assert position["seats_sold"] == 10
    assert position["seats_left"] == 40
    assert position["takings_cents"] == 10_200
    assert position["safety_passed"] == 1
    assert position["effects_cost_cents"] == 3_000
    assert position["effects_grams"] == 2_000
    summary = laser.laser_summary(store, JAN, MAR)
    assert summary["shows"] == 1
    assert summary["seats_sold"] == 10
    assert summary["takings_cents"] == 10_200
    assert summary["effects_by_kind"]["fog"] == 1


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    booked = laser.book(
        ctx_factory("manager"),
        {
            "show_id": str(show["id"]),
            "buyer_name": "Buyer Bea",
            "buyer_email": "bea@example.org",
            "seats": "4",
            "booked_at": "2027-02-01T09:00:00Z",
        },
    )
    checked = laser.check_in(ctx_factory("operator"), {"id": str(booked["id"])})
    assert checked["status"] == "checked_in"
    catalogue = laser.catalogue(ctx_factory("viewer"), {})
    assert catalogue["calibration_valid_days"] == 90
    for command in ("lasershow tickets", "lasershow summary", "lasershow confirm"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("lasershow catalogue", "lasershow quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("lasershow check-in", "lasershow safety-check"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_buyer_history_tickets_across_shows(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    _book(store, int(show["id"]), seats=4)
    rows = laser.buyer_history(store, "BEA@example.org")
    assert len(rows) == 1
    assert rows[0]["title"] == "Aurora over ice"
    assert rows[0]["seats"] == 4
    assert rows[0]["total_cents"] == 4_800
    assert laser.buyer_history(store, "nobody@example.org") == []
