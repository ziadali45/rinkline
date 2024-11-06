"""Noise: licence periods, breaches, complaints, mitigations.

Service functions are tested with typed values and explicit
dates; CLI handlers are tested for parsing and permissions, so
the period a reading falls in can never be chosen by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import noise
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def source(ctx: Ctx) -> Record:
    return noise.add_source(
        ctx("manager"),
        {
            "name": "compressor 1",
            "source": "compressor",
            "rated_tenths_db": "600",
            "location": "plant yard",
        },
    )


def reading(ctx: Ctx, at: str, level: str = "500") -> Record:
    return noise.record(
        ctx("operator"),
        {"recorded_at": at, "boundary_point": "north fence", "level_tenths_db": level},
    )


def test_periods_and_breach_limits_at_boundaries() -> None:
    assert noise.period_for("2027-05-01T06:59:00Z") == "night"
    assert noise.period_for("2027-05-01T07:00:00Z") == "day"
    assert noise.period_for("2027-05-01T18:59:00Z") == "day"
    assert noise.period_for("2027-05-01T19:00:00Z") == "evening"
    assert noise.period_for("2027-05-01T22:59:00Z") == "evening"
    assert noise.period_for("2027-05-01T23:00:00Z") == "night"
    assert noise.is_breach("2027-05-01T10:00:00Z", 550) is False
    assert noise.is_breach("2027-05-01T10:00:00Z", 551) is True
    assert noise.excess_tenths_db("2027-05-01T23:30:00Z", 500) == 50
    assert noise.excess_tenths_db("2027-05-01T10:00:00Z", 500) == 0


def test_response_deadline_depends_on_period() -> None:
    assert noise.response_due_at("2027-05-01T23:50:00Z") == "2027-05-02T23:50:00Z"
    assert noise.response_due_at("2027-05-01T20:00:00Z") == "2027-05-04T20:00:00Z"
    assert noise.response_due_at("2027-05-01T10:00:00Z") == "2027-05-06T10:00:00Z"


def test_reading_verdict_and_over_rating(ctx_factory: Ctx) -> None:
    row = source(ctx_factory)
    entry = noise.record(
        ctx_factory("operator"),
        {
            "recorded_at": "2027-05-01T23:30:00Z",
            "boundary_point": "north fence",
            "level_tenths_db": "640",
            "source_id": str(row["id"]),
        },
    )
    assert entry["period"] == "night"
    assert entry["verdict"] == "breach"
    assert entry["limit_tenths_db"] == 450
    assert entry["excess_tenths_db"] == 190
    assert entry["over_rating"] is True


def test_stored_period_and_verdict_cannot_be_forged(store: Store) -> None:
    with pytest.raises(ValidationError, match="period must be night"):
        store.create(
            "noise_readings",
            {
                "recorded_at": "2027-05-01T23:30:00Z",
                "boundary_point": "north fence",
                "level_tenths_db": 500,
                "period": "day",
                "verdict": "within",
            },
        )
    with pytest.raises(ValidationError, match="verdict must be breach"):
        store.create(
            "noise_readings",
            {
                "recorded_at": "2027-05-01T23:30:00Z",
                "boundary_point": "north fence",
                "level_tenths_db": 500,
                "period": "night",
                "verdict": "within",
            },
        )


def test_complaint_linking_nearest_within_the_hour(ctx_factory: Ctx) -> None:
    for hour in ("23:00", "23:20", "23:40"):
        reading(ctx_factory, f"2027-05-01T{hour}:00Z")
    linked = noise.complain(
        ctx_factory("operator"),
        {
            "received_at": "2027-05-01T23:50:00Z",
            "area": "north street",
            "description": "plant hum keeping children awake",
        },
    )
    assert linked["linked_reading"] is True
    assert linked["response_due_at"] == "2027-05-02T23:50:00Z"
    unlinked = noise.complain(
        ctx_factory("operator"),
        {"received_at": "2027-05-03T23:50:00Z", "area": "north street", "description": "hum again"},
    )
    assert unlinked["linked_reading"] is False
    assert unlinked["reading_id"] is None


def test_overdue_complaints_and_escalation(ctx_factory: Ctx, store: Store) -> None:
    for hour in ("23:00", "23:20", "23:40"):
        reading(ctx_factory, f"2027-05-01T{hour}:00Z")
    noise.complain(
        ctx_factory("operator"),
        {
            "received_at": "2027-05-01T23:50:00Z",
            "area": "north street",
            "description": "plant hum",
        },
    )
    overdue = noise.overdue_complaints(store, datetime(2027, 5, 4, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["days_overdue"] == 1
    report = noise.noise_summary(
        store, datetime(2027, 5, 1, tzinfo=UTC), datetime(2027, 6, 1, tzinfo=UTC)
    )
    assert report["breaches"] == 3
    assert report["licence_review"] is True
    assert report["breaches_by_period"] == {"day": 0, "evening": 0, "night": 3}
    assert report["linked_complaints"] == 1


def test_mitigation_lateness_is_recorded_not_redated(ctx_factory: Ctx) -> None:
    row = source(ctx_factory)
    action = noise.add_mitigation(
        ctx_factory("manager"),
        {
            "source_id": str(row["id"]),
            "kind": "enclosure",
            "planned_at": "2027-05-02T09:00:00Z",
            "due_at": "2027-05-20T09:00:00Z",
            "cost_cents": "125000",
        },
    )
    done = noise.complete(
        ctx_factory("manager"),
        {"id": str(action["id"]), "completed_at": "2027-05-25T09:00:00Z"},
    )
    assert done["status"] == "done"
    assert done["late"] is True
    assert done["days_late"] == 5
    with pytest.raises(ValidationError, match="due_at must be after"):
        noise.add_mitigation(
            ctx_factory("manager"),
            {
                "source_id": str(row["id"]),
                "kind": "silencer",
                "planned_at": "2027-05-02T09:00:00Z",
                "due_at": "2027-05-01T09:00:00Z",
                "cost_cents": "100",
            },
        )


def test_sensitive_noise_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("noise summary", "noise mitigations", "noise overdue", "noise close"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "noise sources")
    require_permission(ctx_factory("operator").actor, "noise complain")
