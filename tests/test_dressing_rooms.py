"""Dressing rooms: turnaround gap, deposits, late check-out."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import dressing_rooms
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def room(ctx: Ctx, code: str = "DR1", capacity: str = "24", step_free: str = "true") -> Record:
    return dressing_rooms.add_room(
        ctx("manager"),
        {
            "code": code,
            "capacity": capacity,
            "showers": "4",
            "step_free": step_free,
            "zone": "home",
        },
    )


def allocate(
    ctx: Ctx,
    entry_room: Record,
    starts: str = "2027-02-01T17:00:00Z",
    ends: str = "2027-02-01T20:00:00Z",
    occupants: str = "20",
    needs_step_free: str = "false",
) -> Record:
    return dressing_rooms.allocate(
        ctx("manager"),
        {
            "room_id": str(entry_room["id"]),
            "team_name": "Home U18",
            "contact_name": "Coach Kim",
            "contact_email": "kim@example.org",
            "starts_at": starts,
            "ends_at": ends,
            "occupants": occupants,
            "needs_step_free": needs_step_free,
        },
    )


def test_deposit_arithmetic_and_cap() -> None:
    assert dressing_rooms.deposit_cents(24) == 6_000
    assert dressing_rooms.deposit_cents(60) == 10_000  # capped
    with pytest.raises(ValidationError, match="at least 1"):
        dressing_rooms.deposit_cents(0)


def test_turnaround_gap_on_both_sides(ctx_factory: Ctx) -> None:
    entry_room = room(ctx_factory)
    allocate(ctx_factory, entry_room)
    with pytest.raises(ConflictError, match="turnaround"):
        allocate(ctx_factory, entry_room, "2027-02-01T20:15:00Z", "2027-02-01T22:00:00Z")
    after = allocate(ctx_factory, entry_room, "2027-02-01T20:30:00Z", "2027-02-01T22:00:00Z")
    assert after["deposit_cents"] == 6_000
    with pytest.raises(ConflictError, match="turnaround"):
        allocate(ctx_factory, entry_room, "2027-02-01T14:00:00Z", "2027-02-01T16:45:00Z")


def test_capacity_and_step_free_refusals(ctx_factory: Ctx) -> None:
    entry_room = room(ctx_factory, code="DR2", capacity="10", step_free="false")
    with pytest.raises(ConflictError, match="exceed room DR2 capacity 10"):
        allocate(ctx_factory, entry_room, occupants="11")
    with pytest.raises(ConflictError, match="no step-free access"):
        allocate(ctx_factory, entry_room, occupants="10", needs_step_free="true")


def test_check_in_window_and_damage_against_deposit(ctx_factory: Ctx) -> None:
    entry_room = room(ctx_factory)
    booking = allocate(ctx_factory, entry_room)
    with pytest.raises(ConflictError, match="check-in opens 45 minutes"):
        dressing_rooms.check_in(
            ctx_factory("operator"), {"id": str(booking["id"]), "at": "2027-02-01T16:00:00Z"}
        )
    dressing_rooms.check_in(
        ctx_factory("operator"), {"id": str(booking["id"]), "at": "2027-02-01T16:30:00Z"}
    )
    with pytest.raises(ValidationError, match="damage_cents must be 0-6000"):
        dressing_rooms.check_out(
            ctx_factory("operator"),
            {"id": str(booking["id"]), "at": "2027-02-01T20:10:00Z", "damage_cents": "6001"},
        )
    out = dressing_rooms.check_out(
        ctx_factory("operator"),
        {"id": str(booking["id"]), "at": "2027-02-01T20:25:00Z", "damage_cents": "1500"},
    )
    assert out["refund_cents"] == 4_500
    assert out["late_minutes"] == 25


def test_cancel_refunds_no_show_keeps_deposit(ctx_factory: Ctx) -> None:
    entry_room = room(ctx_factory)
    first = allocate(ctx_factory, entry_room)
    cancelled = dressing_rooms.cancel(
        ctx_factory("operator"), {"id": str(first["id"]), "at": "2027-02-01T12:00:00Z"}
    )
    assert cancelled["refund_cents"] == 6_000
    second = allocate(ctx_factory, entry_room, "2027-02-02T17:00:00Z", "2027-02-02T20:00:00Z")
    with pytest.raises(ConflictError, match="30 minutes after"):
        dressing_rooms.no_show(
            ctx_factory("operator"), {"id": str(second["id"]), "at": "2027-02-02T17:10:00Z"}
        )
    missed = dressing_rooms.no_show(
        ctx_factory("operator"), {"id": str(second["id"]), "at": "2027-02-02T17:31:00Z"}
    )
    assert missed["refund_cents"] == 0


def test_occupancy_summary_and_permissions(ctx_factory: Ctx) -> None:
    entry_room = room(ctx_factory)
    allocate(ctx_factory, entry_room)
    busy = dressing_rooms.occupancy(ctx_factory("viewer"), {"at": "2027-02-01T18:00:00Z"})
    assert busy["busy_rooms"] == ["DR1"]
    assert "team_name" not in busy
    report = dressing_rooms.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-02-02T00:00:00Z"},
    )
    assert report["occupants"] == 20
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "rooms allocate")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "rooms check-in")
