"""Laser shows: exclusion bands, calibration, tickets, effects."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import laser_show as laser
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _projector(
    store: Store,
    label: str = "Beam-1",
    laser_class: str = "class_3b",
    power: int = 300,
    calibrated: str = "2027-01-20T09:00:00Z",
) -> Record:
    return store.create(
        "laser_projectors",
        {
            "label": label,
            "laser_class": laser_class,
            "power_milliwatts": power,
            "last_calibrated_at": calibrated,
        },
    )


def _show(store: Store, projector_id: int, capacity: int = 100) -> Record:
    return store.create(
        "laser_shows",
        {
            "projector_id": projector_id,
            "title": "Aurora over ice",
            "venue_label": "Main rink",
            "starts_at": "2027-02-20T19:00:00Z",
            "ends_at": "2027-02-20T19:45:00Z",
            "ticket_cents": 1_200,
            "capacity": capacity,
        },
    )


def _book(store: Store, show_id: int, seats: int = 4) -> Record:
    return laser.book_tickets(
        store, show_id, "Buyer Bea", "bea@example.org", seats, "2027-02-01T09:00:00Z"
    )


def test_exclusion_bands_step_with_power() -> None:
    assert laser.exclusion_metres(1) == 3
    assert laser.exclusion_metres(5) == 3
    assert laser.exclusion_metres(6) == 6
    assert laser.exclusion_metres(50) == 6
    assert laser.exclusion_metres(51) == 10
    assert laser.exclusion_metres(500) == 10
    assert laser.exclusion_metres(501) == 15
    assert laser.exclusion_metres(2_000) == 15
    assert laser.exclusion_metres(2_001) == 25
    with pytest.raises(ValidationError, match="must be positive"):
        laser.exclusion_metres(0)


def test_ticket_total_group_discount_basis_points() -> None:
    assert laser.ticket_total_cents(1_200, 4) == 4_800
    assert laser.ticket_total_cents(1_200, 9) == 10_800
    assert laser.ticket_total_cents(1_200, 10) == 10_200
    assert laser.ticket_total_cents(1_200, 20) == 20_400
    with pytest.raises(ValidationError, match="seats must be positive"):
        laser.ticket_total_cents(1_200, 0)


def test_refund_ladder_and_venue_cancellation() -> None:
    starts = "2027-02-20T19:00:00Z"
    assert laser.refund_cents(4_800, starts, "2027-02-13T19:00:00Z", False) == 4_800
    assert laser.refund_cents(4_800, starts, "2027-02-18T19:00:00Z", False) == 2_400
    assert laser.refund_cents(4_800, starts, "2027-02-19T19:00:00Z", False) == 0
    assert laser.refund_cents(4_800, starts, "2027-02-19T19:00:00Z", True) == 4_800


def test_calibration_valid_until_exact_days() -> None:
    assert laser.calibration_valid_until("2027-01-20T09:00:00Z") == "2027-04-20T09:00:00Z"


def test_quote_tickets_shape() -> None:
    quote = laser.quote_tickets(1_200, 10, 300)
    assert quote["total_cents"] == 10_200
    assert quote["group_discount_applies"] is True
    assert quote["exclusion_metres"] == 10


def test_projector_class_power_definitions(store: Store) -> None:
    with pytest.raises(ValidationError, match="class 4 projector is over 500"):
        _projector(store, laser_class="class_4", power=300)
    with pytest.raises(ValidationError, match="class 2 projector is at most 5"):
        _projector(store, laser_class="class_2", power=50)
    projector = _projector(store, laser_class="class_4", power=1_000)
    assert projector["status"] == "in_service"


def test_show_duration_bounds(store: Store) -> None:
    projector = _projector(store)
    with pytest.raises(ValidationError, match="10-180 minutes"):
        store.create(
            "laser_shows",
            {
                "projector_id": projector["id"],
                "title": "Blink",
                "venue_label": "Main rink",
                "starts_at": "2027-02-20T19:00:00Z",
                "ends_at": "2027-02-20T19:05:00Z",
                "ticket_cents": 1_200,
                "capacity": 100,
            },
        )


def test_projector_one_show_at_a_time(store: Store) -> None:
    projector = _projector(store)
    _show(store, int(projector["id"]))
    with pytest.raises(ConflictError, match="already plays show"):
        store.create(
            "laser_shows",
            {
                "projector_id": projector["id"],
                "title": "Second feature",
                "venue_label": "Main rink",
                "starts_at": "2027-02-20T19:30:00Z",
                "ends_at": "2027-02-20T20:15:00Z",
                "ticket_cents": 1_200,
                "capacity": 100,
            },
        )
    later = store.create(
        "laser_shows",
        {
            "projector_id": projector["id"],
            "title": "Late feature",
            "venue_label": "Main rink",
            "starts_at": "2027-02-20T20:00:00Z",
            "ends_at": "2027-02-20T20:45:00Z",
            "ticket_cents": 1_200,
            "capacity": 100,
        },
    )
    assert later["status"] == "scheduled"


def test_ticket_capacity_counted_live(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]), capacity=10)
    booking = _book(store, int(show["id"]), seats=8)
    assert booking["total_cents"] == 9_600
    assert booking["seats_left"] == 2
    with pytest.raises(ConflictError, match="capacity is 10"):
        _book(store, int(show["id"]), seats=3)
    last = _book(store, int(show["id"]), seats=2)
    assert last["seats_left"] == 0


def test_tickets_after_start_refused(store: Store) -> None:
    projector = _projector(store)
    show = _show(store, int(projector["id"]))
    with pytest.raises(ValidationError, match="after the show starts"):
        laser.book_tickets(
            store, int(show["id"]), "Buyer Bea", "bea@example.org", 2, "2027-02-20T19:05:00Z"
        )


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
