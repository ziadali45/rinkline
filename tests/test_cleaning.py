"""Cleaning: area scores, weakest-area failure, corrective deadlines."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import cleaning
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def zone(ctx: Ctx, name: str = "Lobby", frequency: str = "24") -> Record:
    return cleaning.add_zone(
        ctx("manager"), {"name": name, "area_m2": "120.5", "frequency_hours": frequency}
    )


def audit(
    ctx: Ctx,
    place: Record,
    scores: tuple[int, int, int, int] = (22, 21, 20, 23),
    at: str = "2027-01-10T08:00:00Z",
) -> Record:
    return cleaning.audit(
        ctx("operator"),
        {
            "zone_id": str(place["id"]),
            "audited_at": at,
            "floors_score": str(scores[0]),
            "toilets_score": str(scores[1]),
            "lockers_score": str(scores[2]),
            "glass_score": str(scores[3]),
        },
    )


def test_result_bands_and_weakest_area() -> None:
    good = cleaning.result_for({"floors": 22, "toilets": 21, "lockers": 20, "glass": 23})
    assert good == {"total_score": 86, "result": "pass", "weakest_area": "lockers"}
    advisory = cleaning.result_for({"floors": 18, "toilets": 17, "lockers": 16, "glass": 18})
    assert advisory["total_score"] == 69
    assert advisory["result"] == "advisory"
    # Total would pass, but one area under 10 fails the audit outright.
    filthy = cleaning.result_for({"floors": 25, "toilets": 9, "lockers": 25, "glass": 25})
    assert filthy["total_score"] == 84
    assert filthy["result"] == "fail"
    assert filthy["weakest_area"] == "toilets"
    low = cleaning.result_for({"floors": 14, "toilets": 14, "lockers": 14, "glass": 14})
    assert low["result"] == "fail"
    with pytest.raises(ValidationError, match="floors_score must be 0-25"):
        cleaning.result_for({"floors": 26, "toilets": 20, "lockers": 20, "glass": 20})


def test_corrective_deadlines_by_result() -> None:
    assert cleaning.corrective_due("pass", "2027-01-10T08:00:00Z") is None
    assert cleaning.corrective_due("fail", "2027-01-10T08:00:00Z") == "2027-01-11T08:00:00Z"
    assert cleaning.corrective_due("advisory", "2027-01-10T08:00:00Z") == "2027-01-13T08:00:00Z"


def test_audit_opens_and_closes_corrective_action(ctx_factory: Ctx) -> None:
    place = zone(ctx_factory)
    failed = audit(ctx_factory, place, scores=(25, 9, 25, 25))
    assert failed["result"] == "fail"
    assert failed["status"] == "action_required"
    assert failed["corrective_due_at"] == "2027-01-11T08:00:00Z"
    assert failed["auditor_name"] == "operator-one"
    actions = cleaning.actions(ctx_factory("viewer"), {})
    assert [row["id"] for row in actions] == [failed["id"]]
    done = cleaning.correct(
        ctx_factory("operator"), {"id": str(failed["id"]), "at": "2027-01-11T07:00:00Z"}
    )
    assert done["status"] == "corrected"
    assert done["late"] is False


def test_late_correction_is_named_late(ctx_factory: Ctx) -> None:
    place = zone(ctx_factory)
    advisory = audit(ctx_factory, place, scores=(18, 17, 16, 18))
    assert advisory["result"] == "advisory"
    done = cleaning.correct(
        ctx_factory("operator"), {"id": str(advisory["id"]), "at": "2027-01-14T08:00:00Z"}
    )
    assert done["status"] == "corrected_late"
    assert done["late"] is True


def test_due_list_by_frequency_and_never_audited(ctx_factory: Ctx) -> None:
    lobby = zone(ctx_factory)
    zone(ctx_factory, name="Plant room", frequency="168")
    audit(ctx_factory, lobby, at="2027-01-10T08:00:00Z")
    due = cleaning.due(ctx_factory("viewer"), {"at": "2027-01-11T09:00:00Z"})
    by_name = {row["name"]: row for row in due}
    assert by_name["Lobby"]["overdue_hours"] == 1.0
    assert by_name["Plant room"]["last_audited_at"] is None
    not_yet = cleaning.due(ctx_factory("viewer"), {"at": "2027-01-11T07:00:00Z"})
    assert [row["name"] for row in not_yet] == ["Plant room"]


def test_retired_zone_not_audited_and_summary(ctx_factory: Ctx) -> None:
    place = zone(ctx_factory)
    audit(ctx_factory, place)
    audit(ctx_factory, place, scores=(10, 10, 10, 10), at="2027-01-11T08:00:00Z")
    summary = cleaning.summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["audits"] == 2
    assert summary["by_result"] == {"pass": 1, "advisory": 0, "fail": 1}
    assert summary["average_total"] == 63.0
    assert summary["area_averages"]["floors"] == 16.0
    assert summary["open_actions"] == 1
    cleaning.retire_zone(ctx_factory("manager"), {"id": str(place["id"])})
    with pytest.raises(ConflictError, match="is retired"):
        audit(ctx_factory, place, at="2027-01-12T08:00:00Z")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "cleaning summary")
    require_permission(ctx_factory("viewer").actor, "cleaning due")
