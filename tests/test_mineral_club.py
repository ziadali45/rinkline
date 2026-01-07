"""Mineral club: identification tests, deposits, late fees."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import mineral_club
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_mineral_deposit_scratch_gravity_and_late_arithmetic() -> None:
    assert mineral_club.deposit_cents("malachite", 250) == 4_000
    assert mineral_club.deposit_cents("calcite", 250) == 750
    # Quartz states 7.0: half a step either way still identifies.
    assert mineral_club.scratch_ok("quartz", 65)
    assert mineral_club.scratch_ok("quartz", 75)
    assert not mineral_club.scratch_ok("quartz", 64)
    assert mineral_club.gravity_ok("hematite", 515)
    assert mineral_club.gravity_ok("hematite", 530)
    assert not mineral_club.gravity_ok("hematite", 514)
    assert mineral_club.late_fee_cents("2027-01-10T09:00:00Z", "2027-01-10T09:00:00Z") == 0
    assert mineral_club.late_fee_cents("2027-01-10T09:00:00Z", "2027-01-13T09:00:00Z") == 450
    with pytest.raises(ValidationError, match="species must be one of"):
        mineral_club.deposit_cents("diamond", 10)


def test_mineral_loan_return_late_fee_and_quarantine(ctx_factory: Ctx, store: Store) -> None:
    specimen = mineral_club.add_specimen(store, "MN-1", "fluorite", 300)
    sid = int(specimen["id"])
    assert specimen["deposit_cents"] == 2_700
    assert specimen["hardness_x10"] == 40
    loan = mineral_club.loan_specimen(
        store, sid, "Pat Moss", "2027-01-05T09:00:00Z", "2027-01-12T09:00:00Z"
    )
    lid = int(loan["id"])
    assert loan["deposit_cents"] == 2_700
    assert store.get("mineral_specimens", sid)["status"] == "on_loan"
    with pytest.raises(ConflictError, match="specimen"):
        mineral_club.loan_specimen(
            store, sid, "Pat Moss", "2027-01-06T09:00:00Z", "2027-01-13T09:00:00Z"
        )
    with pytest.raises(ConflictError, match="is on_loan"):
        mineral_club.record_test(store, sid, "2027-01-06T10:00:00Z", "Rue", 40, 315)
    returned = mineral_club.return_loan(store, lid, "2027-01-14T09:00:00Z")
    assert returned["late_fee_cents"] == 300
    assert store.get("mineral_specimens", sid)["status"] == "cabinet"
    # A scratch reading a full step soft quarantines the specimen.
    failed = mineral_club.record_test(store, sid, "2027-01-15T09:00:00Z", "Rue", 30, 315)
    assert failed["passed"] == 0
    assert store.get("mineral_specimens", sid)["status"] == "quarantined"
    passed = mineral_club.record_test(store, sid, "2027-01-16T09:00:00Z", "Rue", 42, 318)
    assert passed["passed"] == 1
    assert store.get("mineral_specimens", sid)["status"] == "cabinet"
    summary = mineral_club.mineral_summary(store, JAN, FEB)
    assert summary["loans"] == 1
    assert summary["deposit_cents"] == 2_700
    assert summary["late_fee_cents"] == 300
    assert summary["tests"] == 2
    assert summary["failed_tests"] == 1
    assert summary["cabinet_grams"] == 300
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "minerals specimens")
    require_permission(ctx_factory("viewer").actor, "minerals quote")
    require_permission(ctx_factory("operator").actor, "minerals loan")
