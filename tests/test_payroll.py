"""Payroll: overtime arithmetic, progressive tax, finalisation locks."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import payroll
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def make_staff(store: Store, name: str = "Sam Coach", wage: int = 2_000) -> Record:
    return store.create(
        "staff_members",
        {
            "name": name,
            "role_title": "coach_assistant",
            "hourly_wage_cents": wage,
            "hired_at": "2026-09-01T00:00:00Z",
        },
    )


def make_run(ctx: Ctx) -> Record:
    return payroll.create_run(
        ctx("manager"),
        {
            "period_starts_at": "2027-01-01T00:00:00Z",
            "period_ends_at": "2027-02-01T00:00:00Z",
        },
    )


def test_gross_and_tax_arithmetic() -> None:
    # 40h regular + 10h overtime at 2000/h: 80000 + 30000.
    assert payroll.gross_cents(2_400, 600, 2_000) == 110_000
    # Half-up rounding: 1 minute at 100/h is 1.666.. cents.
    assert payroll.gross_cents(1, 0, 100) == 2
    assert payroll.tax_cents(100_000) == 0
    assert payroll.tax_cents(110_000) == 2_000
    assert payroll.tax_cents(300_000) == 40_000
    assert payroll.tax_cents(400_000) == 80_000
    with pytest.raises(ValidationError, match="gross must be"):
        payroll.tax_cents(-1)


def test_line_snapshots_wage_and_computes_net(ctx_factory: Ctx, store: Store) -> None:
    member = make_staff(store)
    run = make_run(ctx_factory)
    line = payroll.add_line(
        ctx_factory("manager"),
        {
            "run_id": str(run["id"]),
            "staff_id": str(member["id"]),
            "regular_minutes": "2400",
            "overtime_minutes": "600",
        },
    )
    assert line["hourly_wage_cents"] == 2_000
    assert line["gross_cents"] == 110_000
    assert line["tax_cents"] == 2_000
    assert line["net_cents"] == 108_000
    with pytest.raises(ConflictError, match="already has a line"):
        payroll.add_line(
            ctx_factory("manager"),
            {
                "run_id": str(run["id"]),
                "staff_id": str(member["id"]),
                "regular_minutes": "60",
            },
        )


def test_finalise_pay_and_overlap_lock(ctx_factory: Ctx, store: Store) -> None:
    member = make_staff(store)
    other = make_staff(store, name="Jo Cleaner", wage=1_500)
    run = make_run(ctx_factory)
    payroll.add_line(
        ctx_factory("manager"),
        {"run_id": str(run["id"]), "staff_id": str(member["id"]), "regular_minutes": "2400"},
    )
    voided = payroll.add_line(
        ctx_factory("manager"),
        {"run_id": str(run["id"]), "staff_id": str(other["id"]), "regular_minutes": "2400"},
    )
    payroll.void_line(ctx_factory("manager"), {"id": str(voided["id"])})
    finalised = payroll.finalise_run(ctx_factory("manager"), {"id": str(run["id"])})
    assert finalised["total_gross_cents"] == 80_000
    assert finalised["total_tax_cents"] == 0
    assert finalised["lines"] == 1
    with pytest.raises(ConflictError, match="lines are frozen"):
        payroll.add_line(
            ctx_factory("manager"),
            {"run_id": str(run["id"]), "staff_id": str(other["id"]), "regular_minutes": "60"},
        )
    with pytest.raises(ConflictError, match="overlaps finalised payroll run"):
        make_run(ctx_factory)
    with pytest.raises(ValidationError, match="before the period ends"):
        payroll.pay_run(
            ctx_factory("manager"), {"id": str(run["id"]), "at": "2027-01-15T00:00:00Z"}
        )
    paid = payroll.pay_run(
        ctx_factory("manager"), {"id": str(run["id"]), "at": "2027-02-02T00:00:00Z"}
    )
    assert paid["status"] == "paid"
    assert paid["paid_lines"] == 1
    summary = payroll.staff_summary(
        ctx_factory("manager"),
        {
            "staff_id": str(member["id"]),
            "from": "2027-01-01T00:00:00Z",
            "to": "2027-02-01T00:00:00Z",
        },
    )
    assert summary["net_cents"] == 80_000
    assert summary["regular_minutes"] == 2_400


def test_period_bounds_and_manager_only(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="may not pass 31 days"):
        payroll.create_run(
            ctx_factory("manager"),
            {
                "period_starts_at": "2027-01-01T00:00:00Z",
                "period_ends_at": "2027-03-01T00:00:00Z",
            },
        )
    quote = payroll.quote(ctx_factory("manager"), {"gross_cents": "400000"})
    assert quote["tax_cents"] == 80_000
    assert quote["effective_rate_pct"] == 20.0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "payroll quote")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "payroll list")
