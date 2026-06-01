"""Mascot heat limits, breaks, cleaning, and appearance fees.
Mascot tests, split verbatim from the grouped insurance file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import mascot
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def _mascot(store: Store, name: str = "Blaze") -> Record:
    return store.create(
        "mascots",
        {"name": name, "performer_name": "Pat Performer", "costume_size": "l"},
    )


def test_mascot_fee_arithmetic_and_heat_cap() -> None:
    assert mascot.appearance_fee_cents(30, 0) == 22_500
    assert mascot.appearance_fee_cents(20, 12) == 20_540
    assert mascot.quote_fee(10, 0)["fee_cents"] == 17_500
    with pytest.raises(ValidationError, match="at most 30 minutes"):
        mascot.appearance_fee_cents(31, 0)
    with pytest.raises(ValidationError, match="must be positive"):
        mascot.appearance_fee_cents(0, 0)
    with pytest.raises(ValidationError, match="must not be negative"):
        mascot.appearance_fee_cents(10, -1)


def test_appearance_needs_fresh_cleaning(store: Store) -> None:
    row = _mascot(store)
    mid = int(row["id"])
    with pytest.raises(ConflictError, match="no costume cleaning"):
        mascot.book_appearance(
            store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 0
        )
    cleaning = mascot.record_cleaning(store, mid, "2027-01-20T09:00:00Z", "steam", 4_500)
    assert cleaning["covers_until"] == "2027-01-27T09:00:00Z"
    with pytest.raises(ConflictError, match="limit is 7 days"):
        mascot.book_appearance(
            store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 0
        )
    mascot.record_cleaning(store, mid, "2027-01-30T09:00:00Z", "wash", 3_000)
    booked = mascot.book_appearance(
        store, mid, "Family skate", "2027-02-01T12:00:00Z", "2027-02-01T12:20:00Z", 5
    )
    assert booked["fee_cents"] == 20_225
    assert booked["minutes"] == 20.0
    assert booked["break_after_minutes"] == 15


def test_mascot_break_and_shift_length(store: Store) -> None:
    row = _mascot(store, "Frosty")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "steam", 4_500)
    mascot.book_appearance(
        store, mid, "Morning skate", "2027-02-01T10:00:00Z", "2027-02-01T10:30:00Z", 0
    )
    with pytest.raises(ConflictError, match="out of costume"):
        mascot.book_appearance(
            store, mid, "Encore", "2027-02-01T10:40:00Z", "2027-02-01T11:00:00Z", 0
        )
    rested = mascot.book_appearance(
        store, mid, "Encore", "2027-02-01T10:45:00Z", "2027-02-01T11:05:00Z", 0
    )
    assert rested["status"] == "booked"
    with pytest.raises(ValidationError, match="at most 30 minutes"):
        mascot.book_appearance(
            store, mid, "Marathon", "2027-02-01T14:00:00Z", "2027-02-01T14:31:00Z", 0
        )


def test_resting_mascot_takes_no_appearances(store: Store) -> None:
    row = _mascot(store, "Puck")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "spot", 1_200)
    store.transition("mascots", mid, "resting")
    with pytest.raises(ConflictError):
        mascot.book_appearance(
            store, mid, "Party", "2027-02-01T12:00:00Z", "2027-02-01T12:15:00Z", 0
        )


def test_mascot_position_summary_and_permissions(store: Store, ctx_factory: Ctx) -> None:
    row = _mascot(store, "Glacier")
    mid = int(row["id"])
    mascot.record_cleaning(store, mid, "2027-02-01T08:00:00Z", "dry_clean", 6_000)
    first = mascot.book_appearance(
        store, mid, "School visit", "2027-02-01T10:00:00Z", "2027-02-01T10:30:00Z", 10
    )
    store.transition("mascot_appearances", int(first["id"]), "completed")
    cancelled = mascot.book_appearance(
        store, mid, "Sponsor photo", "2027-02-02T10:00:00Z", "2027-02-02T10:10:00Z", 0
    )
    store.transition("mascot_appearances", int(cancelled["id"]), "cancelled")
    position = mascot.mascot_position(
        store, mid, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 4, 1, tzinfo=UTC)
    )
    assert position["appearances"] == 1
    assert position["completed"] == 1
    assert position["costume_minutes"] == 30.0
    assert position["fees_cents"] == 22_950
    assert position["travel_km"] == 10
    assert position["cleaning_cost_cents"] == 6_000
    summary = mascot.mascot_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 4, 1, tzinfo=UTC)
    )
    assert summary["appearances"] == 2
    assert summary["cancelled"] == 1
    assert summary["fees_cents"] == 22_950
    assert summary["mascots_active"] == 1
    require_permission(ctx_factory("viewer").actor, "mascot quote")
    require_permission(ctx_factory("operator").actor, "mascot complete")
    for command in ("mascot mascots", "mascot book", "mascot position"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
