"""Synchronised skating and video review: tenths, windows, evidence.

Scores are exact tenths computed from element and deduction events;
a challenge is lawful only inside ninety seconds and overturns
only on two angles, and exports die fourteen days after export.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import synchro, video_review
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def team(ctx: Ctx, roster: str = "12") -> Record:
    return synchro.add_team(
        ctx("manager"), {"name": "Ice Diamonds", "level": "senior", "roster_size": roster}
    )


def performance(ctx: Ctx, team_id: int) -> Record:
    row: Record = synchro.performance(
        ctx("manager"),
        {
            "team_id": str(team_id),
            "event_label": "National short",
            "programme": "short",
            "skaters_fielded": "12",
            "performed_at": "2027-01-16T15:00:00Z",
        },
    )
    return row


def camera(ctx: Ctx, code: str = "CAM-1", angle: str = "goal_line", fps: str = "100") -> Record:
    return video_review.add_camera(
        ctx("manager"),
        {"code": code, "angle": angle, "fps": fps, "installed_at": "2027-01-01T09:00:00Z"},
    )


def challenge(ctx: Ctx, lodged: str = "2027-01-16T20:01:00Z") -> Record:
    row: Record = video_review.lodge(
        ctx("operator"),
        {
            "game_label": "Reds v Blues",
            "team_name": "Reds",
            "kind": "goal",
            "play_at": "2027-01-16T20:00:00Z",
            "lodged_at": lodged,
        },
    )
    return row


def test_roster_bounds_by_level(ctx_factory: Ctx) -> None:
    assert synchro.roster_ok("senior", 8) is True
    assert synchro.roster_ok("senior", 16) is True
    assert synchro.roster_ok("senior", 17) is False
    assert synchro.roster_ok("juvenile", 6) is True
    with pytest.raises(ValidationError, match="level must be one of"):
        synchro.roster_ok("pro", 12)
    with pytest.raises(ValidationError, match="outside 8-16 for senior"):
        team(ctx_factory, roster="20")
    row = team(ctx_factory)
    with pytest.raises(ValidationError, match="more skaters than the roster"):
        synchro.record_performance(
            ctx_factory("manager").store,
            int(row["id"]),
            "Exhibition",
            "free",
            13,
            "2027-01-17T15:00:00Z",
        )


def test_score_is_elements_less_mechanical_deductions(ctx_factory: Ctx, store: Store) -> None:
    row = team(ctx_factory)
    skate = performance(ctx_factory, int(row["id"]))
    wheel = synchro.element(
        ctx_factory("operator"),
        {
            "performance_id": str(skate["id"]),
            "element": "wheel",
            "base_value_tenths": "320",
            "grade_tenths": "15",
        },
    )
    assert wheel["element_score_tenths"] == 335
    synchro.record_element(store, int(skate["id"]), "block", 280, -10)
    synchro.record_element(store, int(skate["id"]), "intersection", 350, 20)
    fall = synchro.deduction(
        ctx_factory("operator"),
        {"performance_id": str(skate["id"]), "kind": "fall", "noted_at": "2027-01-16T15:02:00Z"},
    )
    assert fall["tenths"] == 10
    synchro.record_deduction(store, int(skate["id"]), "interruption", "2027-01-16T15:03:00Z")
    score = synchro.score(ctx_factory("viewer"), {"id": str(skate["id"])})
    assert score["elements"] == 3
    assert score["technical_tenths"] == 975
    assert score["deductions_tenths"] == 30
    assert score["total_tenths"] == 945
    with pytest.raises(ValidationError, match="deduction kind must be one of"):
        synchro.deduction_tenths("booing")
    report = synchro.synchro_summary(store, JAN, MAR)
    assert report["performances"] == 1
    assert report["by_programme"]["short"] == 1
    assert report["deductions"] == 2
    assert report["deduction_tenths"] == 30
    assert report["falls"] == 1
    assert report["teams_by_level"]["senior"] == 1
    for command in ("synchro team-add", "synchro performance", "synchro summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "synchro score")
    require_permission(ctx_factory("operator").actor, "synchro element")


def test_challenge_window_and_one_failed_challenge(ctx_factory: Ctx, store: Store) -> None:
    assert (
        video_review.challenge_lateness_seconds("2027-01-16T20:00:00Z", "2027-01-16T20:01:30Z") == 0
    )
    assert (
        video_review.challenge_lateness_seconds("2027-01-16T20:00:00Z", "2027-01-16T20:02:00Z")
        == 30
    )
    with pytest.raises(ConflictError, match="30 seconds past the window"):
        challenge(ctx_factory, lodged="2027-01-16T20:02:00Z")
    first = challenge(ctx_factory)
    assert first["seconds_to_spare"] == 30
    assert first["decision"] == ""
    decided = video_review.decide(
        ctx_factory("manager"),
        {
            "id": str(first["id"]),
            "decision": "confirmed",
            "evidence_angles": "2",
            "decided_by": "manager-one",
            "decided_at": "2027-01-16T20:05:00Z",
        },
    )
    assert decided["status"] == "decided"
    with pytest.raises(ConflictError, match="already used its challenge"):
        video_review.lodge_challenge(
            store,
            "Reds v Blues",
            "Reds",
            "offside",
            "2027-01-16T20:30:00Z",
            "2027-01-16T20:30:40Z",
        )
    with pytest.raises(ConflictError, match="is decided"):
        video_review.decide_challenge(
            store, int(first["id"]), "overturned", 3, "manager-one", "2027-01-16T20:06:00Z"
        )


def test_overturn_needs_two_angles_and_export_retention(ctx_factory: Ctx, store: Store) -> None:
    first = challenge(ctx_factory)
    with pytest.raises(ValidationError, match="at least 2 evidence angles"):
        video_review.decide_challenge(
            store, int(first["id"]), "overturned", 1, "manager-one", "2027-01-16T20:05:00Z"
        )
    video_review.decide_challenge(
        store, int(first["id"]), "overturned", 2, "manager-one", "2027-01-16T20:05:00Z"
    )
    assert video_review.export_deadline("2027-01-17T09:00:00Z") == "2027-01-31T09:00:00Z"
    export = video_review.export(
        ctx_factory("manager"),
        {
            "challenge_id": str(first["id"]),
            "recipient_name": "League office",
            "purpose": "league_review",
            "exported_at": "2027-01-17T09:00:00Z",
        },
    )
    assert export["delete_by_at"] == "2027-01-31T09:00:00Z"
    due = video_review.exports_due_deletion(store, datetime(2027, 2, 2, tzinfo=UTC))
    assert [row["id"] for row in due] == [export["id"]]
    assert due[0]["days_overdue"] == 1
    deleted = video_review.delete_export(
        ctx_factory("manager"), {"id": str(export["id"]), "deleted_at": "2027-02-02T09:00:00Z"}
    )
    assert deleted["status"] == "deleted"
    assert video_review.exports_due_deletion(store, datetime(2027, 2, 3, tzinfo=UTC)) == []


def test_camera_fitness_by_angle_and_summary(ctx_factory: Ctx, store: Store) -> None:
    assert video_review.camera_fit("goal_line", 50) is True
    assert video_review.camera_fit("goal_line", 49) is False
    assert video_review.camera_fit("bench", 25) is True
    with pytest.raises(ValidationError, match="angle must be one of"):
        video_review.camera_fit("roof", 100)
    row = camera(ctx_factory)
    unfit = video_review.camera_check(
        ctx_factory("operator"),
        {
            "camera_id": str(row["id"]),
            "checked_at": "2027-01-16T18:00:00Z",
            "measured_fps": "30",
            "checker_name": "operator-one",
        },
    )
    assert unfit["fit"] == 0
    assert unfit["camera_status"] == "out_of_service"
    fit = video_review.record_camera_check(
        store, int(row["id"]), "2027-01-16T19:00:00Z", 100, "operator-one"
    )
    assert fit["camera_status"] == "in_service"
    first = challenge(ctx_factory)
    video_review.decide_challenge(
        store, int(first["id"]), "overturned", 2, "manager-one", "2027-01-16T20:05:00Z"
    )
    report = video_review.replay_summary(store, JAN, MAR)
    assert report["challenges"] == 1
    assert report["by_kind"]["goal"] == 1
    assert report["overturned"] == 1
    assert report["camera_checks"] == 2
    assert report["camera_checks_unfit"] == 1
    assert report["cameras_in_service"] == 1
    for command in ("replay decide", "replay exports", "replay summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "replay cameras")
    require_permission(ctx_factory("operator").actor, "replay challenge")
