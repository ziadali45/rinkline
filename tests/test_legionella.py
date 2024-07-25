"""Water outlets: flush temperatures, overdue order, remedial."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import legionella
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def outlet(ctx: Ctx, code: str = "SHOWER1", supply: str = "hot", sentinel: str = "true") -> Record:
    return legionella.add_outlet(
        ctx("manager"),
        {
            "code": code,
            "kind": "shower",
            "supply": supply,
            "location": "changing",
            "flush_interval_days": "7",
            "sentinel": sentinel,
        },
    )


def flush(ctx: Ctx, entry_outlet: Record, at: str, tenths: str, seconds: str = "120") -> Record:
    return legionella.flush(
        ctx("operator"),
        {
            "outlet_id": str(entry_outlet["id"]),
            "flushed_at": at,
            "duration_seconds": seconds,
            "temp_tenths_c": tenths,
            "flushed_by": "Walt Water",
        },
    )


def test_temperature_thresholds_exact() -> None:
    assert legionella.temperature_passes("hot", 500)
    assert not legionella.temperature_passes("hot", 499)
    assert legionella.temperature_passes("cold", 200)
    assert not legionella.temperature_passes("cold", 201)


def test_short_flush_refuses_and_failed_flush_remedials(ctx_factory: Ctx) -> None:
    shower = outlet(ctx_factory)
    with pytest.raises(ValidationError, match="at least 60 seconds"):
        flush(ctx_factory, shower, "2027-02-01T09:00:00Z", "550", seconds="30")
    failed = flush(ctx_factory, shower, "2027-02-01T09:00:00Z", "450")
    assert failed["status"] == "failed"
    rows = legionella.sentinels(ctx_factory("viewer"), {"at": "2027-02-01T10:00:00Z"})
    assert rows[0]["status"] == "remedial"
    with pytest.raises(ConflictError, match="passing flush"):
        legionella.release(
            ctx_factory("manager"), {"id": str(shower["id"]), "at": "2027-02-02T09:00:00Z"}
        )
    flush(ctx_factory, shower, "2027-02-02T08:00:00Z", "560")
    released = legionella.release(
        ctx_factory("manager"), {"id": str(shower["id"]), "at": "2027-02-02T09:00:00Z"}
    )
    assert released["status"] == "in_service"


def test_overdue_sorted_worst_first(ctx_factory: Ctx) -> None:
    first = outlet(ctx_factory, code="TAP1", supply="cold", sentinel="false")
    second = outlet(ctx_factory, code="TAP2", supply="cold", sentinel="false")
    flush(ctx_factory, first, "2027-02-01T09:00:00Z", "150")
    flush(ctx_factory, second, "2027-02-10T09:00:00Z", "150")
    rows = legionella.overdue(ctx_factory("viewer"), {"at": "2027-02-20T09:00:00Z"})
    assert [row["code"] for row in rows] == ["TAP1", "TAP2"]
    assert rows[0]["days_overdue"] == 12


def test_interval_ceiling_and_permissions(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="more than 31 days"):
        legionella.add_outlet(
            ctx_factory("manager"),
            {
                "code": "TAP9",
                "kind": "tap",
                "supply": "cold",
                "location": "concourse",
                "flush_interval_days": "45",
                "sentinel": "false",
            },
        )
    report = legionella.summary(
        ctx_factory("manager"),
        {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"},
    )
    assert report["flushes"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "water release")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "water flush")
