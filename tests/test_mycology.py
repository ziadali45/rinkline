"""Mycology: foray capacity, exact fees, identified finds."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import mycology
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
START = "2027-01-10T09:00:00Z"


def make_foray(store: Store, places: int = 2) -> int:
    foray = mycology.add_foray(store, "MY-1", "Ash Wood", "Rue Leader", START, places)
    return int(foray["id"])


def test_fee_arithmetic_by_kind() -> None:
    assert mycology.fee_cents("member") == 800
    assert mycology.fee_cents("guest") == 1_500
    assert mycology.fee_cents("junior") == 400
    assert mycology.party_fee_cents(2, 1, 3) == 4_300
    assert mycology.party_fee_cents(0, 0, 0) == 0
    with pytest.raises(ValidationError, match="member_kind"):
        mycology.fee_cents("patron")
    with pytest.raises(ValidationError, match="cannot be negative"):
        mycology.party_fee_cents(-1, 0, 0)
    assert mycology.quote_mycology(2, 1, 3)["fee_cents"] == 4_300


def test_capacity_and_fee_inside_booking(store: Store) -> None:
    foray_id = make_foray(store, places=2)
    first = mycology.book_place(store, foray_id, "Sam", "member", "2027-01-02T09:00:00Z")
    assert first["fee_cents"] == 800
    assert first["places_left"] == 1
    second = mycology.book_place(store, foray_id, "Jo", "guest", "2027-01-02T10:00:00Z")
    assert second["fee_cents"] == 1_500
    assert second["places_left"] == 0
    with pytest.raises(ConflictError, match="is full at 2 places"):
        mycology.book_place(store, foray_id, "Kit", "junior", "2027-01-02T11:00:00Z")
    store.transition("mycology_forays", foray_id, "completed")
    with pytest.raises(ConflictError, match="is completed"):
        mycology.book_place(store, foray_id, "Kit", "junior", "2027-01-11T09:00:00Z")


def test_finds_need_identifier_and_verification(store: Store) -> None:
    foray_id = make_foray(store)
    with pytest.raises(ValidationError, match="predates"):
        mycology.record_find(store, foray_id, "chanterelle", "edible", 300, "2027-01-09T09:00:00Z")
    with pytest.raises(ValidationError, match="named identifier"):
        mycology.record_find(store, foray_id, "death cap", "toxic", 100, "2027-01-10T10:00:00Z")
    edible = mycology.record_find(
        store, foray_id, "chanterelle", "edible", 300, "2027-01-10T10:00:00Z"
    )
    toxic = mycology.record_find(
        store, foray_id, "death cap", "toxic", 100, "2027-01-10T10:30:00Z", "Rue Leader"
    )
    verified = mycology.verify_find(store, int(edible["id"]))
    assert verified["status"] == "verified"
    with pytest.raises(ConflictError, match="is verified"):
        mycology.verify_find(store, int(edible["id"]))
    assert mycology.verify_find(store, int(toxic["id"]))["status"] == "verified"


def test_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    foray_id = make_foray(store, places=5)
    mycology.book_place(store, foray_id, "Sam", "member", "2027-01-02T09:00:00Z")
    mycology.book_place(store, foray_id, "Jo", "junior", "2027-01-02T10:00:00Z")
    edible = mycology.record_find(store, foray_id, "porcini", "edible", 450, "2027-01-10T10:00:00Z")
    mycology.record_find(store, foray_id, "porcini", "edible", 200, "2027-01-10T11:00:00Z")
    mycology.record_find(
        store, foray_id, "fly agaric", "toxic", 150, "2027-01-10T11:30:00Z", "Rue Leader"
    )
    mycology.verify_find(store, int(edible["id"]))
    summary = mycology.mycology_summary(store, JAN, FEB)
    assert summary["forays"] == 1
    assert summary["bookings"] == 2
    assert summary["fees_cents"] == 1_200
    assert summary["finds_by_edibility"] == {"edible": 2, "toxic": 1, "unknown": 0}
    # Only the verified edible find counts as food weight.
    assert summary["verified_edible_grams"] == 450
    assert summary["unverified_finds"] == 2
    empty = mycology.mycology_summary(store, FEB, datetime(2027, 3, 1, tzinfo=UTC))
    assert empty["forays"] == 0
    assert empty["fees_cents"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "mycology finds")
    require_permission(ctx_factory("operator").actor, "mycology book")
    require_permission(ctx_factory("viewer").actor, "mycology quote")
