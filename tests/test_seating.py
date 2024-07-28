"""Seating: accessible minimum, sellable capacity, safety faults."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import seating
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def section(ctx: Ctx, name: str = "North", accessible: str = "4") -> Record:
    return seating.add_section(
        ctx("manager"),
        {
            "name": name,
            "row_count": "10",
            "seats_per_row": "20",
            "accessible_seats": accessible,
            "segregated_seats": "6",
        },
    )


def fault(
    ctx: Ctx, entry_section: Record, row: str, seat: str, kind: str = "broken_shell"
) -> Record:
    return seating.report_fault(
        ctx("operator"),
        {
            "section_id": str(entry_section["id"]),
            "row_number": row,
            "seat_number": seat,
            "kind": kind,
            "reported_at": "2027-02-01T09:00:00Z",
        },
    )


def test_capacity_and_accessible_arithmetic() -> None:
    assert seating.section_capacity(10, 20) == 200
    assert seating.accessible_minimum(200) == 2
    assert seating.accessible_minimum(50) == 1
    assert seating.accessible_minimum(250) == 3


def test_open_section_must_keep_accessible_seats(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="at least 2 accessible"):
        section(ctx_factory, accessible="1")


def test_faults_reduce_sellable_and_cannot_double_book_a_seat(ctx_factory: Ctx) -> None:
    entry_section = section(ctx_factory)
    fault(ctx_factory, entry_section, "3", "7")
    with pytest.raises(ConflictError, match="already has open fault"):
        fault(ctx_factory, entry_section, "3", "7", kind="graffiti")
    with pytest.raises(ValidationError, match="has 10 rows"):
        fault(ctx_factory, entry_section, "11", "1")
    report = seating.capacity(ctx_factory("viewer"), {})
    assert report["sections"][0]["sellable"] == 193  # 200 - 1 fault - 6 segregated
    assert report["total_accessible"] == 4


def test_safety_faults_block_reopening_and_write_off(ctx_factory: Ctx) -> None:
    entry_section = section(ctx_factory)
    entry_fault = fault(ctx_factory, entry_section, "1", "1", kind="loose_fixing")
    with pytest.raises(ConflictError, match="never written off"):
        seating.write_off(
            ctx_factory("manager"), {"id": str(entry_fault["id"]), "at": "2027-02-02T09:00:00Z"}
        )
    seating.section_status(
        ctx_factory("manager"),
        {"id": str(entry_section["id"]), "status": "closed", "at": "2027-02-02T09:00:00Z"},
    )
    with pytest.raises(ConflictError, match="open safety fault"):
        seating.section_status(
            ctx_factory("manager"),
            {"id": str(entry_section["id"]), "status": "open", "at": "2027-02-03T09:00:00Z"},
        )
    seating.repair(
        ctx_factory("manager"),
        {
            "id": str(entry_fault["id"]),
            "at": "2027-02-03T10:00:00Z",
            "repair_note": "new fixings torqued",
        },
    )
    reopened = seating.section_status(
        ctx_factory("manager"),
        {"id": str(entry_section["id"]), "status": "open", "at": "2027-02-04T09:00:00Z"},
    )
    assert reopened["status"] == "open"


def test_ageing_and_permissions(ctx_factory: Ctx) -> None:
    entry_section = section(ctx_factory)
    fault(ctx_factory, entry_section, "2", "2", kind="graffiti")
    rows = seating.ageing(ctx_factory("manager"), {"at": "2027-03-15T09:00:00Z", "days": "30"})
    assert rows[0]["age_days"] == 42
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "seating repair")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "seating fault")
