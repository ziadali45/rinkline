"""Permits: month-clamped renewal, audit suspension, lapse reports."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import permits
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def permit(ctx: Ctx, **overrides: str) -> Record:
    values = {
        "name": "Music licence",
        "authority": "Licensing Board",
        "reference": "MUS-2027-1",
        "category": "music",
        "issued_at": "2027-01-31T00:00:00Z",
        "expires_at": "2028-01-31T00:00:00Z",
        "validity_months": "12",
        "fee_cents": "45000",
    }
    values.update(overrides)
    return permits.add_permit(ctx("manager"), values)


def test_add_months_clamps_to_month_end() -> None:
    jan31 = datetime(2027, 1, 31, tzinfo=UTC)
    assert permits.add_months(jan31, 1) == datetime(2027, 2, 28, tzinfo=UTC)
    assert permits.add_months(jan31, 12) == datetime(2028, 1, 31, tzinfo=UTC)
    assert permits.add_months(datetime(2027, 12, 15, tzinfo=UTC), 2) == datetime(
        2028, 2, 15, tzinfo=UTC
    )


def test_renewal_extends_from_later_date(ctx_factory: Ctx) -> None:
    entry = permit(ctx_factory)
    early = permits.renew(
        ctx_factory("manager"),
        {
            "id": str(entry["id"]),
            "renewed_at": "2027-12-01T00:00:00Z",
            "fee_cents": "46000",
            "reference": "REN-1",
        },
    )
    assert early["new_expires_at"] == "2029-01-31T00:00:00Z"
    late = permits.renew(
        ctx_factory("manager"),
        {
            "id": str(entry["id"]),
            "renewed_at": "2029-03-15T00:00:00Z",
            "fee_cents": "46000",
            "reference": "REN-2",
        },
    )
    assert late["new_expires_at"] == "2030-03-15T00:00:00Z"


def test_failed_audit_suspends_immediately(ctx_factory: Ctx) -> None:
    entry = permit(ctx_factory)
    passed = permits.audit(
        ctx_factory("operator"),
        {
            "permit_id": str(entry["id"]),
            "audited_at": "2027-06-01T10:00:00Z",
            "auditor": "Board inspector",
            "outcome": "pass",
            "findings_count": "0",
        },
    )
    assert passed["permit_suspended"] is False
    with pytest.raises(ValidationError, match="passing audit"):
        permits.audit(
            ctx_factory("operator"),
            {
                "permit_id": str(entry["id"]),
                "audited_at": "2027-06-02T10:00:00Z",
                "auditor": "Board inspector",
                "outcome": "pass",
                "findings_count": "2",
            },
        )
    failed = permits.audit(
        ctx_factory("operator"),
        {
            "permit_id": str(entry["id"]),
            "audited_at": "2027-07-01T10:00:00Z",
            "auditor": "Board inspector",
            "outcome": "fail",
            "findings_count": "3",
            "findings_due_at": "2027-08-01T00:00:00Z",
        },
    )
    assert failed["permit_suspended"] is True
    current = ctx_factory("manager").store.get("permits", int(entry["id"]))
    assert current["status"] == "suspended"


def test_expiring_lapsed_and_summary(ctx_factory: Ctx) -> None:
    permit(ctx_factory)
    permit(
        ctx_factory,
        name="Occupancy certificate",
        reference="OCC-9",
        category="occupancy",
        issued_at="2026-01-01T00:00:00Z",
        expires_at="2027-01-01T00:00:00Z",
    )
    soon = permits.expiring(
        ctx_factory("viewer"), {"at": "2027-12-15T00:00:00Z", "within_days": "60"}
    )
    assert [(row["name"], row["days_left"]) for row in soon] == [("Music licence", 47)]
    lapsed = permits.lapsed(ctx_factory("manager"), {"at": "2027-02-01T00:00:00Z"})
    assert [(row["name"], row["days_lapsed"]) for row in lapsed] == [("Occupancy certificate", 31)]
    report = permits.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2028-01-01T00:00:00Z"},
    )
    assert report["permits"] == 2
    assert report["active"] == 2
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "permits renew")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "permits audit")
