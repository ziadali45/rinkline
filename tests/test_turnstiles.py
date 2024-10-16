"""Turnstiles: counter deltas and admission reconciliation."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import turnstiles
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def lane(ctx: Ctx) -> Record:
    return turnstiles.add_lane(
        ctx("manager"), {"code": "T-1", "location": "main entrance", "kind": "bidirectional"}
    )


def reading(ctx: Ctx, row: Record, at: str, counter: str, direction: str = "entry") -> Record:
    return turnstiles.record_reading(
        ctx("operator"),
        {"lane_id": str(row["id"]), "recorded_at": at, "counter": counter, "direction": direction},
    )


def test_variance_arithmetic() -> None:
    assert turnstiles.variance_pct(1020, 1000) == 2
    assert turnstiles.variance_pct(950, 1000) == -5
    assert turnstiles.occupancy(500, 450) == 50


def test_counter_never_goes_backwards(ctx_factory: Ctx) -> None:
    row = lane(ctx_factory)
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "1000")
    with pytest.raises(ValidationError, match="went backwards"):
        reading(ctx_factory, row, "2027-05-01T10:00:00Z", "999")


def test_reconcile_flags_variance(ctx_factory: Ctx) -> None:
    row = lane(ctx_factory)
    reading(ctx_factory, row, "2027-05-01T09:00:00Z", "1000")
    reading(ctx_factory, row, "2027-05-01T12:00:00Z", "1600")
    report = turnstiles.reconcile(
        ctx_factory("manager"),
        {"from": "2027-05-01T00:00:00Z", "to": "2027-05-02T00:00:00Z", "admitted": "500"},
    )
    assert report["counted_entries"] == 600
    assert report["variance_pct"] == 20
    assert report["flagged"] is True
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "turnstiles reconcile")
