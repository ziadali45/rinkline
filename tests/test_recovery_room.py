"""Per-slice tests for recovery_room, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import recovery_room
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_recovery_dose_bands_chlorine_and_screening() -> None:
    assert recovery_room.in_band("sauna", 800) is True
    assert recovery_room.in_band("sauna", 950) is True
    assert recovery_room.in_band("sauna", 951) is False
    assert recovery_room.in_band("cold_plunge", 79) is False
    assert recovery_room.in_band("cold_plunge", 150) is True
    assert recovery_room.chlorine_ok(10) is True
    assert recovery_room.chlorine_ok(30) is True
    assert recovery_room.chlorine_ok(31) is False
    assert recovery_room.screening_clears(False, False, False, False) is True
    assert recovery_room.screening_clears(False, False, False, True) is False


def test_recovery_plunge_needs_clear_screening_and_water_pass(
    ctx_factory: Ctx, store: Store
) -> None:
    plunge = recovery_room.add_facility(store, "PLUNGE-1", "cold_plunge", 4)
    pid = int(plunge["id"])
    assert plunge["band_tenths_c"] == [80, 150]
    assert plunge["max_minutes"] == 5
    with pytest.raises(ConflictError, match="no cleared screening"):
        recovery_room.book_session(store, pid, "Mia Member", "2027-01-10T10:00:00Z", 3, 100)
    refused = recovery_room.screen_member(
        store, "Mia Member", "2027-01-10T09:00:00Z", True, False, False, False, "Screener Sue"
    )
    assert refused["cleared"] == 0
    with pytest.raises(ConflictError, match="no cleared screening"):
        recovery_room.book_session(store, pid, "Mia Member", "2027-01-10T10:00:00Z", 3, 100)
    recovery_room.screen_member(
        store, "Cal Clear", "2027-01-10T09:00:00Z", False, False, False, False, "Screener Sue"
    )
    with pytest.raises(ConflictError, match="cap at 5 minutes"):
        recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 6, 100)
    with pytest.raises(ConflictError, match="outside its band"):
        recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 3, 160)
    session = recovery_room.book_session(store, pid, "Cal Clear", "2027-01-10T10:00:00Z", 3, 100)
    assert session["fee_cents"] == 800
    recovery_room.complete_session(store, int(session["id"]), "2027-01-10T10:05:00Z")
    sauna = recovery_room.add_facility(store, "SAUNA-1", "sauna", 8)
    with pytest.raises(ConflictError, match="only the cold plunge"):
        recovery_room.test_water(store, int(sauna["id"]), "2027-01-10T11:00:00Z", 20, "Tester Tess")
    failed = recovery_room.test_water(store, pid, "2027-01-10T11:00:00Z", 45, "Tester Tess")
    assert failed["passed"] == 0
    assert store.get("recovery_facilities", pid)["status"] == "closed_water"
    recovery_room.test_water(store, pid, "2027-01-10T12:00:00Z", 20, "Tester Tess")
    assert store.get("recovery_facilities", pid)["status"] == "open"
    summary = recovery_room.recovery_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["fees_cents"] == 800
    assert summary["screenings_refused"] == 1
    assert summary["water_failures"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "recovery screen")
    require_permission(ctx_factory("operator").actor, "recovery book")
