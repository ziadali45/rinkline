"""Sponsor activation: counted deliverables and make-good.

Fulfilment is delivered over contracted in basis points, a
shortfall under the floor at the window end earns make-good
units, category exclusivity cannot be sold twice, and seat
draws cannot pass the seats promised.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import sponsor_activation as activation
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
DEC = datetime(2027, 12, 31, tzinfo=UTC)


def _sponsorship(
    store: Store, name: str = "Northgate Bank", category: str = "banking", exclusive: int = 1
) -> Record:
    return store.create(
        "sponsorships",
        {
            "sponsor_name": name,
            "category": category,
            "contact_email": "sponsor@example.org",
            "exclusive": exclusive,
            "fee_cents": 5_000_000,
            "starts_at": "2027-01-01T00:00:00Z",
            "ends_at": "2027-12-01T00:00:00Z",
        },
    )


def _deliverable(
    store: Store, sponsorship_id: int, kind: str = "board_weeks", units: int = 40
) -> Record:
    return store.create(
        "activation_deliverables",
        {
            "sponsorship_id": sponsorship_id,
            "kind": kind,
            "contracted_units": units,
            "unit_value_cents": 25_000,
        },
    )


def test_fulfilment_and_shortfall_arithmetic() -> None:
    assert activation.fulfilment_basis_points(36, 40) == 9_000
    assert activation.fulfilment_basis_points(44, 40) == 11_000
    assert activation.shortfall_units(30, 40) == 10
    assert activation.shortfall_units(44, 40) == 0
    assert activation.shortfall_value_cents(30, 40, 25_000) == 250_000
    quote = activation.quote_fulfilment(30, 40, 25_000)
    assert quote["make_good_due"] is True
    assert activation.quote_fulfilment(36, 40, 25_000)["make_good_due"] is False
    with pytest.raises(ValidationError, match="contracted must be positive"):
        activation.fulfilment_basis_points(1, 0)


def test_category_exclusivity_cannot_be_sold_twice(store: Store) -> None:
    _sponsorship(store)
    with pytest.raises(ConflictError, match="exclusivity is already sold"):
        _sponsorship(store, "Rival Bank")
    non_exclusive = _sponsorship(store, "Local Garage", "automotive", exclusive=0)
    assert non_exclusive["status"] == "active"
    also_non_exclusive = _sponsorship(store, "Other Garage", "automotive", exclusive=0)
    assert also_non_exclusive["category"] == "automotive"


def test_delivery_counts_and_over_delivery_stated(store: Store) -> None:
    sponsorship = _sponsorship(store)
    deliverable = _deliverable(store, int(sponsorship["id"]))
    did = int(deliverable["id"])
    first = activation.record_delivery(store, did, "2027-03-01T09:00:00Z", 30, "PHOTO-1")
    assert first["delivered_units"] == 30
    assert first["fulfilment_basis_points"] == 7_500
    assert first["over_delivered_units"] == 0
    final = activation.record_delivery(store, did, "2027-06-01T09:00:00Z", 14, "PHOTO-2")
    assert final["delivered_units"] == 44
    assert final["over_delivered_units"] == 4
    assert store.get("activation_deliverables", did)["status"] == "fulfilled"


def test_delivery_outside_window_does_not_count(store: Store) -> None:
    sponsorship = _sponsorship(store)
    deliverable = _deliverable(store, int(sponsorship["id"]))
    with pytest.raises(ConflictError, match="outside the sponsorship window"):
        activation.record_delivery(
            store, int(deliverable["id"]), "2027-12-15T09:00:00Z", 5, "PHOTO-LATE"
        )


def test_shortfall_at_window_end_earns_make_good(store: Store) -> None:
    sponsorship = _sponsorship(store)
    deliverable = _deliverable(store, int(sponsorship["id"]))
    did = int(deliverable["id"])
    activation.record_delivery(store, did, "2027-03-01T09:00:00Z", 30, "PHOTO-1")
    early = activation.assess_deliverable(store, did, "2027-06-01T09:00:00Z")
    assert early["make_good_units"] == 0
    assert early["status"] == "open"
    assessed = activation.assess_deliverable(store, did, "2027-12-01T09:00:00Z")
    assert assessed["fulfilment_basis_points"] == 7_500
    assert assessed["shortfall_units"] == 10
    assert assessed["shortfall_value_cents"] == 250_000
    assert assessed["make_good_units"] == 10
    assert assessed["status"] == "short"


def test_deliverable_at_floor_earns_no_make_good(store: Store) -> None:
    sponsorship = _sponsorship(store)
    deliverable = _deliverable(store, int(sponsorship["id"]))
    did = int(deliverable["id"])
    activation.record_delivery(store, did, "2027-03-01T09:00:00Z", 36, "PHOTO-1")
    assessed = activation.assess_deliverable(store, did, "2027-12-01T09:00:00Z")
    assert assessed["fulfilment_basis_points"] == 9_000
    assert assessed["make_good_units"] == 0
    assert assessed["status"] == "open"


def test_hospitality_draws_capped_at_promised_seats(store: Store) -> None:
    sponsorship = _sponsorship(store)
    sid = int(sponsorship["id"])
    _deliverable(store, sid, "hospitality_seats", units=20)
    draw = activation.draw_seats(store, sid, "2027-03-05T19:00:00Z", 12, "Bank guests")
    assert draw["seats_promised"] == 20
    assert draw["seats_left"] == 8
    with pytest.raises(ConflictError, match="over the 20 seats promised"):
        activation.draw_seats(store, sid, "2027-03-12T19:00:00Z", 9, "More guests")
    with pytest.raises(ConflictError, match="outside the sponsorship window"):
        activation.draw_seats(store, sid, "2027-12-20T19:00:00Z", 2, "Late guests")


def test_position_and_summary(store: Store) -> None:
    sponsorship = _sponsorship(store)
    sid = int(sponsorship["id"])
    boards = _deliverable(store, sid)
    seats = _deliverable(store, sid, "hospitality_seats", units=20)
    activation.record_delivery(store, int(boards["id"]), "2027-03-01T09:00:00Z", 40, "PHOTO-1")
    activation.draw_seats(store, sid, "2027-03-05T19:00:00Z", 8, "Bank guests")
    assert seats["kind"] == "hospitality_seats"
    position = activation.sponsorship_position(store, sid)
    assert position["fee_cents"] == 5_000_000
    assert position["contracted_value_cents"] == 40 * 25_000 + 20 * 25_000
    assert position["shortfall_value_cents"] == 20 * 25_000
    assert position["hospitality_seats_drawn"] == 8
    summary = activation.activation_summary(store, JAN, DEC)
    assert summary["sponsorships"] == 1
    assert summary["units_delivered"] == 40
    assert summary["hospitality_seats_drawn"] == 8


def test_activation_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "activation quote")
    require_permission(ctx_factory("operator").actor, "activation delivery")
    for command in ("activation sponsorships", "activation assess", "activation seats"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_expiring_sponsorships_flag_short_deliverables(store: Store) -> None:
    sponsorship = _sponsorship(store)
    deliverable = _deliverable(store, int(sponsorship["id"]))
    activation.record_delivery(store, int(deliverable["id"]), "2027-03-01T09:00:00Z", 20, "PHOTO-1")
    at = datetime(2027, 11, 1, tzinfo=UTC)
    assert activation.expiring_sponsorships(store, at, 7) == []
    expiring = activation.expiring_sponsorships(store, at, 60)
    assert len(expiring) == 1
    assert expiring[0]["sponsor_name"] == "Northgate Bank"
    assert expiring[0]["days_left"] == 30
    assert expiring[0]["deliverables_short"] == 1
    with pytest.raises(ValidationError, match="must be positive"):
        activation.expiring_sponsorships(store, at, 0)


def test_category_position_shortfall_exposure(store: Store) -> None:
    sponsorship = _sponsorship(store)
    _deliverable(store, int(sponsorship["id"]))
    position = activation.category_position(store, "banking")
    assert position["sponsorships"] == 1
    assert position["exclusive"] == 1
    assert position["fee_cents"] == 5_000_000
    assert position["shortfall_value_cents"] == 40 * 25_000
    with pytest.raises(ValidationError, match="unknown category"):
        activation.category_position(store, "crypto")
