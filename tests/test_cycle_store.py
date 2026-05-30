"""Cycle store: permit capacity, notice dates, and disposal.
Cycle-store tests, split verbatim from the grouped clock file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import cycle_store
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def rack(ctx: Ctx, code: str = "RACK-1", capacity: str = "2") -> Record:
    return cycle_store.add_rack(
        ctx("manager"),
        {"code": code, "kind": "hoop", "capacity": capacity, "location": "north wall"},
    )


def test_permit_price_end_and_capacity_are_exact(ctx_factory: Ctx) -> None:
    assert cycle_store.permit_price_cents(3) == 1800
    assert cycle_store.permit_end("2027-01-01T09:00:00Z", 3) == "2027-04-01T09:00:00Z"
    with pytest.raises(ValidationError, match="months must be 1-24"):
        cycle_store.permit_price_cents(25)
    row = rack(ctx_factory)
    first = cycle_store.permit(
        ctx_factory("manager"),
        {
            "rack_id": str(row["id"]),
            "owner_name": "Sam",
            "frame_number": "FRAME-9",
            "starts_at": "2027-01-01T09:00:00Z",
            "months": "3",
        },
    )
    assert first["price_cents"] == 1800
    assert first["ends_at"] == "2027-04-01T09:00:00Z"
    assert first["rack_places_left"] == 1
    with pytest.raises(ConflictError, match="already holds permit"):
        cycle_store.permit(
            ctx_factory("manager"),
            {
                "rack_id": str(row["id"]),
                "owner_name": "Jo",
                "frame_number": "FRAME-9",
                "starts_at": "2027-01-02T09:00:00Z",
                "months": "1",
            },
        )
    cycle_store.permit(
        ctx_factory("manager"),
        {
            "rack_id": str(row["id"]),
            "owner_name": "Jo",
            "frame_number": "FRAME-10",
            "starts_at": "2027-01-02T09:00:00Z",
            "months": "1",
        },
    )
    with pytest.raises(ConflictError, match="is full"):
        cycle_store.permit(
            ctx_factory("manager"),
            {
                "rack_id": str(row["id"]),
                "owner_name": "Kim",
                "frame_number": "FRAME-11",
                "starts_at": "2027-01-03T09:00:00Z",
                "months": "1",
            },
        )
    places = cycle_store.occupancy_cmd(ctx_factory("viewer"), {})
    assert places[0]["live_permits"] == 2
    assert places[0]["places_left"] == 0


def test_permit_renewal_starts_at_old_end(ctx_factory: Ctx, store: Store) -> None:
    row = rack(ctx_factory, capacity="5")
    first = cycle_store.issue_permit(
        store, int(row["id"]), "Sam", "FRAME-9", "2027-01-01T09:00:00Z", 2
    )
    renewed = cycle_store.renew_permit(store, int(first["id"]), 1)
    assert renewed["starts_at"] == "2027-03-02T09:00:00Z"
    assert renewed["ends_at"] == "2027-04-01T09:00:00Z"
    assert renewed["price_cents"] == 600
    assert renewed["renewed_from"] == first["id"]
    assert store.get("cycle_permits", int(first["id"]))["status"] == "expired"
    with pytest.raises(ConflictError, match="is expired"):
        cycle_store.renew_permit(store, int(first["id"]), 1)


def test_abandoned_notice_removal_and_disposal_dates(ctx_factory: Ctx) -> None:
    row = rack(ctx_factory)
    assert cycle_store.removal_date("2027-01-01T09:00:00Z") == "2027-01-29T09:00:00Z"
    noticed = cycle_store.notice(
        ctx_factory("operator"),
        {
            "rack_id": str(row["id"]),
            "description": "red frame, flat tyres",
            "noticed_at": "2027-01-01T09:00:00Z",
        },
    )
    assert noticed["remove_after_at"] == "2027-01-29T09:00:00Z"
    with pytest.raises(ConflictError, match="removal is early"):
        cycle_store.remove(
            ctx_factory("manager"),
            {
                "id": str(noticed["id"]),
                "removed_at": "2027-01-20T09:00:00Z",
                "lock_cut_authorised_by": "manager-one",
            },
        )
    with pytest.raises(ValidationError, match="named authorisation"):
        cycle_store.remove(
            ctx_factory("manager"),
            {
                "id": str(noticed["id"]),
                "removed_at": "2027-01-29T09:00:00Z",
                "lock_cut_authorised_by": " ",
            },
        )
    removed = cycle_store.remove(
        ctx_factory("manager"),
        {
            "id": str(noticed["id"]),
            "removed_at": "2027-01-29T09:00:00Z",
            "lock_cut_authorised_by": "manager-one",
        },
    )
    assert removed["reclaim_until_at"] == "2027-02-28T09:00:00Z"
    with pytest.raises(ConflictError, match="reclaim hold"):
        cycle_store.dispose(
            ctx_factory("manager"),
            {"id": str(noticed["id"]), "disposed_at": "2027-02-20T09:00:00Z"},
        )
    disposed = cycle_store.dispose(
        ctx_factory("manager"),
        {"id": str(noticed["id"]), "disposed_at": "2027-02-28T09:00:00Z"},
    )
    assert disposed["status"] == "disposed"


def test_cycle_summary_counts_revenue_and_repairs(ctx_factory: Ctx, store: Store) -> None:
    row = rack(ctx_factory, capacity="5")
    cycle_store.issue_permit(store, int(row["id"]), "Sam", "FRAME-9", "2027-01-05T09:00:00Z", 2)
    cycle_store.report_repair(
        ctx_factory("operator"),
        {"rack_id": str(row["id"]), "reported_at": "2027-01-06T09:00:00Z", "fault": "bent hoop"},
    )
    report = cycle_store.cycle_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["permits_issued"] == 1
    assert report["permit_revenue_cents"] == 1200
    assert report["permits_live"] == 1
    assert report["repairs_open"] == 1
    assert report["racks_by_kind"]["hoop"] == 1
    for command in ("cyclestore permits", "cyclestore permit", "cyclestore summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "cyclestore occupancy")
    require_permission(ctx_factory("operator").actor, "cyclestore notice-abandoned")
