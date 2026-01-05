"""Canoe club: crew windows, load ceilings, buoyancy sidelines."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import canoe_club
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_canoe_crew_load_fee_and_buoyancy_arithmetic() -> None:
    assert canoe_club.crew_ok("solo", 1)
    assert not canoe_club.crew_ok("solo", 2)
    assert canoe_club.crew_ok("voyageur", 6)
    assert not canoe_club.crew_ok("voyageur", 2)
    assert canoe_club.load_kg(2, 30) == 190
    # Two hours in a tandem at full price, then member share off.
    assert canoe_club.hire_fee_cents("tandem", 120, "casual") == 2_200
    assert canoe_club.hire_fee_cents("tandem", 120, "member") == 1_870
    assert canoe_club.hire_fee_cents("solo", 90, "patron") == 735
    assert canoe_club.buoyancy_passed(8_500)
    assert not canoe_club.buoyancy_passed(8_499)
    with pytest.raises(ValidationError, match="kind must be one of"):
        canoe_club.crew_ok("raft", 2)
    with pytest.raises(ValidationError, match="tier must be one of"):
        canoe_club.hire_fee_cents("solo", 60, "gold")


def test_canoe_booking_launch_return_and_buoyancy(ctx_factory: Ctx, store: Store) -> None:
    hull = canoe_club.add_canoe(store, "CN-1", "tandem")
    cid = int(hull["id"])
    assert hull["load_ceiling_kg"] == 260
    member = canoe_club.add_member(
        store, "Jo Reed", "jo@example.org", "member", "2027-01-02T09:00:00Z"
    )
    mid = int(member["id"])
    # Three paddlers pass the tandem crew window before load counts.
    with pytest.raises(ValidationError, match="carries 1-2 paddlers"):
        canoe_club.book_canoe(store, cid, mid, "2027-01-10T09:00:00Z", "2027-01-10T11:00:00Z", 3, 0)
    # Two paddlers plus 101 kg of gear pass the 260 kg ceiling.
    with pytest.raises(ConflictError, match="ceiling of 260 kg"):
        canoe_club.book_canoe(
            store, cid, mid, "2027-01-10T09:00:00Z", "2027-01-10T11:00:00Z", 2, 101
        )
    booking = canoe_club.book_canoe(
        store, cid, mid, "2027-01-10T09:00:00Z", "2027-01-10T11:00:00Z", 2, 40
    )
    bid = int(booking["id"])
    assert booking["fee_cents"] == 1_870
    assert store.get("canoes", cid)["status"] == "booked"
    canoe_club.launch_booking(store, bid)
    assert store.get("canoes", cid)["status"] == "on_water"
    with pytest.raises(ConflictError, match="is on_water"):
        canoe_club.record_buoyancy_check(store, cid, "2027-01-10T12:00:00Z", "Sam", 9_000)
    canoe_club.return_booking(store, bid)
    assert store.get("canoes", cid)["status"] == "racked"
    failed = canoe_club.record_buoyancy_check(store, cid, "2027-01-11T09:00:00Z", "Sam", 8_000)
    assert failed["passed"] == 0
    assert store.get("canoes", cid)["status"] == "sidelined"
    passed = canoe_club.record_buoyancy_check(store, cid, "2027-01-12T09:00:00Z", "Sam", 9_100)
    assert passed["passed"] == 1
    assert store.get("canoes", cid)["status"] == "racked"
    summary = canoe_club.canoe_summary(store, JAN, FEB)
    assert summary["bookings"] == 1
    assert summary["fee_cents"] == 1_870
    assert summary["checks"] == 2
    assert summary["failed_checks"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "canoes member-add")
    require_permission(ctx_factory("viewer").actor, "canoes catalogue")
    require_permission(ctx_factory("operator").actor, "canoes buoyancy-check")
