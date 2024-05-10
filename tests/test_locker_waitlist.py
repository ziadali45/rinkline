"""Locker waitlist: first-come offers, 48h window, acceptance terms."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import lockers, lockers_waitlist
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def join(ctx: Ctx, holder: str, joined_at: str, size: str = "large") -> Record:
    return lockers_waitlist.join_waitlist(
        ctx("operator"),
        {"holder_name": holder, "size": size, "zone": "north", "joined_at": joined_at},
    )


def add_locker(ctx: Ctx, label: str = "N-01", size: str = "large") -> Record:
    return lockers.add_locker(ctx("manager"), {"label": label, "size": size, "zone": "north"})


def test_duplicate_live_queue_entry_refused(ctx_factory: Ctx) -> None:
    join(ctx_factory, "Sam Skater", "2027-01-01T09:00:00Z")
    with pytest.raises(ConflictError, match="already queues"):
        join(ctx_factory, "sam skater", "2027-01-02T09:00:00Z")
    other_size = join(ctx_factory, "Sam Skater", "2027-01-02T09:00:00Z", size="small")
    assert other_size["status"] == "waiting"


def test_offer_goes_to_queue_head_only(ctx_factory: Ctx) -> None:
    first = join(ctx_factory, "First Holder", "2027-01-01T09:00:00Z")
    second = join(ctx_factory, "Second Holder", "2027-01-01T10:00:00Z")
    locker = add_locker(ctx_factory)
    offered = lockers_waitlist.offer_locker(
        ctx_factory("operator"),
        {"locker_id": str(locker["id"]), "at": "2027-01-03T09:00:00Z"},
    )
    assert offered["id"] == first["id"]
    assert offered["offered_locker_id"] == locker["id"]
    assert offered["offer_expires_at"] == "2027-01-05T09:00:00Z"
    position = lockers_waitlist.waitlist_position(
        ctx_factory("operator"), {"id": str(second["id"])}
    )
    assert position["position"] == 2
    assert position["status"] == "waiting"


def test_offer_needs_available_matching_locker(ctx_factory: Ctx) -> None:
    join(ctx_factory, "Sam Skater", "2027-01-01T09:00:00Z")
    small = add_locker(ctx_factory, label="N-02", size="small")
    with pytest.raises(ConflictError, match="nobody queues for a small"):
        lockers_waitlist.offer_locker(
            ctx_factory("operator"),
            {"locker_id": str(small["id"]), "at": "2027-01-03T09:00:00Z"},
        )


def test_accept_assigns_on_normal_terms(ctx_factory: Ctx, store: Store) -> None:
    entry = join(ctx_factory, "Sam Skater", "2027-01-01T09:00:00Z")
    locker = add_locker(ctx_factory)
    lockers_waitlist.offer_locker(
        ctx_factory("operator"),
        {"locker_id": str(locker["id"]), "at": "2027-01-03T09:00:00Z"},
    )
    assigned = lockers_waitlist.accept_offer(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "accepted_at": "2027-01-04T09:00:00Z", "days": "30"},
    )
    assert assigned["status"] == "occupied"
    assert assigned["holder_name"] == "Sam Skater"
    assert assigned["rented_until"] == "2027-02-03T09:00:00Z"
    assert assigned["rent_cents"] == 2_500
    assert assigned["deposit_cents"] == 3_750
    assert store.get("locker_waitlist", int(entry["id"]))["status"] == "accepted"


def test_lapsed_offer_expires_and_cannot_accept(ctx_factory: Ctx) -> None:
    entry = join(ctx_factory, "Sam Skater", "2027-01-01T09:00:00Z")
    locker = add_locker(ctx_factory)
    lockers_waitlist.offer_locker(
        ctx_factory("operator"),
        {"locker_id": str(locker["id"]), "at": "2027-01-03T09:00:00Z"},
    )
    with pytest.raises(ConflictError, match="offer expired at"):
        lockers_waitlist.accept_offer(
            ctx_factory("operator"),
            {"id": str(entry["id"]), "accepted_at": "2027-01-06T09:00:00Z", "days": "30"},
        )
    swept = lockers_waitlist.expire_offers(ctx_factory("manager"), {"at": "2027-01-06T09:00:00Z"})
    assert swept["expired_ids"] == [entry["id"]]
    rejoined = join(ctx_factory, "Sam Skater", "2027-01-07T09:00:00Z")
    assert rejoined["status"] == "waiting"


def test_cancel_and_sensitive_queue_list(ctx_factory: Ctx) -> None:
    entry = join(ctx_factory, "Sam Skater", "2027-01-01T09:00:00Z")
    cancelled = lockers_waitlist.cancel_waitlist(ctx_factory("operator"), {"id": str(entry["id"])})
    assert cancelled["status"] == "cancelled"
    assert not Actor(id=1, name="ola", role="operator").can("lockers waitlist")
    assert Actor(id=2, name="mia", role="manager").can("lockers waitlist")
    rows = lockers_waitlist.list_waitlist(ctx_factory("manager"), {"status": "cancelled"})
    assert [row["holder_name"] for row in rows] == ["Sam Skater"]
