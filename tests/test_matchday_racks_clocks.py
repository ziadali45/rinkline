"""Cycle store and game clock: capacity, notice dates, drift, horn.

Every date is explicit and every price, variance, and deadline is
asserted exactly, because these are the numbers a desk argues from
when a permit, a removal, or a clearance is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import cycle_store, game_clock
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def rack(ctx: Ctx, code: str = "RACK-1", capacity: str = "2") -> Record:
    return cycle_store.add_rack(
        ctx("manager"),
        {"code": code, "kind": "hoop", "capacity": capacity, "location": "north wall"},
    )


def clock(ctx: Ctx, code: str = "CLK-1") -> Record:
    return game_clock.add_clock(
        ctx("manager"), {"code": code, "sheet_label": "Main", "display_digits": "4"}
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
    report = cycle_store.cycle_summary(store, JAN, MAR)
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


def test_clock_levels_drift_and_horn_bounds() -> None:
    assert game_clock.period_seconds("senior") == 1200
    assert game_clock.period_seconds("junior") == 900
    assert game_clock.period_seconds("youth") == 720
    assert game_clock.period_seconds("mini") == 600
    with pytest.raises(ValidationError, match="level must be one of"):
        game_clock.period_seconds("pro")
    assert game_clock.sync_ok(500) is True
    assert game_clock.sync_ok(-501) is False
    assert game_clock.horn_ok(85) is True
    assert game_clock.horn_ok(84) is False
    with pytest.raises(ValidationError, match="decibels must be 0-140"):
        game_clock.horn_ok(141)


def test_clock_clearance_names_the_reason(ctx_factory: Ctx, store: Store) -> None:
    row = clock(ctx_factory)
    at = datetime(2027, 1, 10, 18, tzinfo=UTC)
    assert game_clock.clock_clearance(store, int(row["id"]), at)["reason"] == (
        "no sync check recorded"
    )
    failed = game_clock.sync(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "checked_at": "2027-01-10T17:00:00Z",
            "drift_ms": "750",
            "checker_name": "operator-one",
        },
    )
    assert failed["passed"] == 0
    assert failed["valid_until"] == "2027-01-17T17:00:00Z"
    refused = game_clock.clock_clearance(store, int(row["id"]), at)
    assert refused["cleared"] is False
    assert "latest sync check failed" in str(refused["reason"])
    game_clock.record_sync(store, int(row["id"]), "2027-01-10T17:30:00Z", 120, "operator-one")
    cleared = game_clock.clock_clearance(store, int(row["id"]), at)
    assert cleared["cleared"] is True
    assert cleared["latest_drift_ms"] == 120
    stale = game_clock.clock_clearance(store, int(row["id"]), datetime(2027, 1, 20, 18, tzinfo=UTC))
    assert stale["cleared"] is False
    assert "is stale" in str(stale["reason"])


def test_period_variance_and_horn_sidelining(ctx_factory: Ctx, store: Store) -> None:
    row = clock(ctx_factory)
    period = game_clock.period(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "game_label": "U16 final",
            "level": "junior",
            "period_number": "2",
            "played_seconds": "905",
            "stoppages": "11",
            "stoppage_seconds": "240",
            "recorded_at": "2027-01-10T19:00:00Z",
        },
    )
    assert period["regulation_seconds"] == 900
    assert period["variance_seconds"] == 5
    assert period["within_tolerance"] is True
    quiet = game_clock.horn(
        ctx_factory("operator"),
        {
            "clock_id": str(row["id"]),
            "tested_at": "2027-01-10T20:00:00Z",
            "decibels": "80",
            "tester_name": "operator-one",
        },
    )
    assert quiet["passed"] == 0
    assert quiet["clock_status"] == "out_of_service"
    loud = game_clock.record_horn_test(
        store, int(row["id"]), "2027-01-11T09:00:00Z", 92, "operator-one"
    )
    assert loud["clock_status"] == "in_service"
    report = game_clock.clock_summary(store, JAN, MAR)
    assert report["periods"] == 1
    assert report["stoppages"] == 11
    assert report["stoppage_seconds"] == 240
    assert report["horn_tests"] == 2
    assert report["horn_failed"] == 1
    assert report["clocks_in_service"] == 1
    for command in ("gameclock clock-add", "gameclock summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "gameclock clearance")
    require_permission(ctx_factory("operator").actor, "gameclock sync")
