"""Per-slice tests for staff_clocking, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import staff_clocking
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _staff(store: Store, name: str, wage: int = 2000) -> Record:
    return store.create(
        "staff_members",
        {
            "name": name,
            "role_title": "ice_technician",
            "hourly_wage_cents": wage,
            "hired_at": "2026-09-01T09:00:00Z",
        },
    )


def _shift(store: Store, staff_id: int, starts: str, ends: str, area: str = "ice") -> Record:
    return store.create(
        "staff_shifts",
        {"staff_id": staff_id, "starts_at": starts, "ends_at": ends, "area": area},
    )


def test_clock_in_window_and_clock_out_overtime_pay(ctx_factory: Ctx, store: Store) -> None:
    member = _staff(store, "Ivy Ice")
    shift = _shift(store, int(member["id"]), "2027-01-10T06:00:00Z", "2027-01-10T15:00:00Z")
    sid = str(shift["id"])
    ctx = ctx_factory("operator")
    with pytest.raises(ValidationError, match="opens 30 minutes before"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T05:29:00Z"})
    with pytest.raises(ValidationError, match="after the shift ends"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T15:00:00Z"})
    started = staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T05:30:00Z"})
    assert started["status"] == "in_progress"
    with pytest.raises(ValidationError, match="must follow clock-in"):
        staff_clocking.clock_out(ctx, {"id": sid, "at": "2027-01-10T05:30:00Z"})
    with pytest.raises(ValidationError, match="fit inside the clocked span"):
        staff_clocking.clock_out(
            ctx, {"id": sid, "at": "2027-01-10T06:30:00Z", "break_minutes": "60"}
        )
    done = staff_clocking.clock_out(
        ctx, {"id": sid, "at": "2027-01-10T15:00:00Z", "break_minutes": "30"}
    )
    # 570 clocked minutes less the break: 480 plain, 60 at time-and-half.
    assert done["paid_minutes"] == 540
    assert done["pay_cents"] == 480 * 2000 // 60 + 60 * 3000 // 60
    with pytest.raises(ConflictError, match="is completed"):
        staff_clocking.clock_in(ctx, {"id": sid, "at": "2027-01-10T15:30:00Z"})


def test_shift_swap_hours_totals_and_coverage_gaps(ctx_factory: Ctx, store: Store) -> None:
    ivy = _staff(store, "Ivy Ice")
    ron = _staff(store, "Ron Rentals", wage=1500)
    first = _shift(store, int(ivy["id"]), "2027-01-10T06:00:00Z", "2027-01-10T10:00:00Z")
    second = _shift(
        store, int(ivy["id"]), "2027-01-10T12:00:00Z", "2027-01-10T16:00:00Z", "rentals"
    )
    manager = ctx_factory("manager")
    with pytest.raises(ValidationError, match="already holds this shift"):
        staff_clocking.swap_shift(manager, {"id": str(second["id"]), "to_staff_id": str(ivy["id"])})
    swapped = staff_clocking.swap_shift(
        manager, {"id": str(second["id"]), "to_staff_id": str(ron["id"])}
    )
    assert swapped["staff_id"] == ron["id"]
    ctx = ctx_factory("operator")
    for shift, out_at in ((first, "2027-01-10T10:00:00Z"), (second, "2027-01-10T16:00:00Z")):
        staff_clocking.clock_in(ctx, {"id": str(shift["id"]), "at": str(shift["starts_at"])})
        staff_clocking.clock_out(ctx, {"id": str(shift["id"]), "at": out_at})
    hours = staff_clocking.hours(
        manager, {"from": "2027-01-10T00:00:00Z", "to": "2027-01-11T00:00:00Z"}
    )
    assert [(row["name"], row["paid_minutes"], row["pay_cents"]) for row in hours] == [
        ("Ivy Ice", 240, 8000),
        ("Ron Rentals", 240, 6000),
    ]
    coverage = staff_clocking.coverage(ctx_factory("viewer"), {"at": "2027-01-10T12:00:00Z"})
    assert coverage["scheduled_by_area"]["ice"] == 1
    assert coverage["scheduled_by_area"]["rentals"] == 1
    assert coverage["understaffed_areas"] == ["concessions", "front_desk", "plant"]
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "staff hours")
    require_permission(ctx_factory("viewer").actor, "shifts coverage")
