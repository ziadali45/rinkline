"""Per-slice tests for antidoping, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import antidoping
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_antidoping_gap_arithmetic_and_station_discipline(ctx_factory: Ctx, store: Store) -> None:
    assert antidoping.observed_gap_minutes("2027-01-10T20:00:00Z", "2027-01-10T21:00:00Z") == 60
    with pytest.raises(ValidationError, match="before notification"):
        antidoping.observed_gap_minutes("2027-01-10T20:00:00Z", "2027-01-10T19:59:00Z")
    with pytest.raises(ConflictError, match="no station check"):
        antidoping.open_session(
            store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
        )
    failed = antidoping.record_station_check(
        store, "2027-01-10T18:00:00Z", True, False, True, "Checker Cyd"
    )
    assert failed["passed"] == 0
    assert failed["station_open"] is False
    with pytest.raises(ConflictError, match="failed its check today"):
        antidoping.open_session(
            store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
        )
    antidoping.record_station_check(store, "2027-01-10T19:00:00Z", True, True, True, "Checker Cyd")
    session = antidoping.open_session(
        store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
    )
    assert session["status"] == "open"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "antidoping samples")
    require_permission(ctx_factory("viewer").actor, "antidoping catalogue")


def test_antidoping_kit_custody_seal_match_and_handover(store: Store) -> None:
    antidoping.record_station_check(store, "2027-01-10T18:00:00Z", True, True, True, "Checker Cyd")
    session = antidoping.open_session(
        store, "League final", "Testing Authority", "2027-01-10T20:00:00Z", "Chap Chas"
    )
    kit = store.create(
        "sample_kits",
        {
            "kit_code": "KIT-1",
            "seal_number": "SEAL-99",
            "kind": "urine",
            "received_at": "2027-01-05T09:00:00Z",
        },
    )
    kid = int(kit["id"])
    with pytest.raises(ConflictError, match="not issued"):
        antidoping.seal_sample(
            store,
            int(session["id"]),
            kid,
            "SMP-1",
            "2027-01-10T20:05:00Z",
            "2027-01-10T20:40:00Z",
        )
    antidoping.issue_kit(store, kid, "2027-01-10T20:00:00Z")
    with pytest.raises(ConflictError, match="is issued"):
        antidoping.issue_kit(store, kid, "2027-01-10T20:01:00Z")
    sample = antidoping.seal_sample(
        store,
        int(session["id"]),
        kid,
        "SMP-1",
        "2027-01-10T20:05:00Z",
        "2027-01-10T21:20:00Z",
    )
    assert sample["gap_minutes"] == 75
    assert sample["gap_flagged"] is True  # past the observed hour
    assert store.get("sample_kits", kid)["status"] == "sealed"
    with pytest.raises(ConflictError, match="sample stands"):
        antidoping.void_kit(store, kid, "seal_broken", "2027-01-10T21:30:00Z")
    with pytest.raises(ConflictError, match="does not match kit seal SEAL-99"):
        antidoping.hand_over(
            store, int(sample["id"]), "Courier Cal", "SEAL-00", "2027-01-10T22:00:00Z"
        )
    with pytest.raises(ValidationError, match="before the sample was sealed"):
        antidoping.hand_over(
            store, int(sample["id"]), "Courier Cal", "SEAL-99", "2027-01-10T21:00:00Z"
        )
    handed = antidoping.hand_over(
        store, int(sample["id"]), "Courier Cal", "SEAL-99", "2027-01-10T22:00:00Z"
    )
    assert handed["courier_name"] == "Courier Cal"
    assert store.get("doping_samples", int(sample["id"]))["status"] == "handed_over"
    spare = store.create(
        "sample_kits",
        {
            "kit_code": "KIT-2",
            "seal_number": "SEAL-100",
            "kind": "blood",
            "received_at": "2027-01-05T09:00:00Z",
        },
    )
    voided = antidoping.void_kit(store, int(spare["id"]), "kit_damaged", "2027-01-10T22:30:00Z")
    assert voided["status"] == "void"
    assert voided["void_reason"] == "kit_damaged"
    summary = antidoping.antidoping_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["samples_sealed"] == 1
    assert summary["gaps_flagged"] == 1
    assert summary["gap_minutes_total"] == 75
    assert summary["handovers"] == 1
    assert summary["kits_by_status"]["void"] == 1
