"""Security: retention bounds, footage windows, fault restore."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import security
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def camera(ctx: Ctx, code: str = "CAM1", zone: str = "entrance") -> Record:
    return security.add_camera(
        ctx("operator"),
        {
            "code": code,
            "zone": zone,
            "retention_days": "30",
            "privacy_masked": "false",
            "installed_at": "2027-01-01T00:00:00Z",
        },
    )


def request(ctx: Ctx, cam: Record, **overrides: str) -> Record:
    values = {
        "camera_id": str(cam["id"]),
        "requester_name": "Pat Officer",
        "requester_email": "pat@example.org",
        "organisation": "City Police",
        "legal_basis": "police_request",
        "footage_from": "2027-02-01T18:00:00Z",
        "footage_to": "2027-02-01T19:00:00Z",
        "requested_at": "2027-02-03T09:00:00Z",
    }
    values.update(overrides)
    return security.request_footage(ctx("manager"), values)


def test_retention_and_mask_rules(ctx_factory: Ctx) -> None:
    with pytest.raises(ValidationError, match="retention_days must be 7-90"):
        security.add_camera(
            ctx_factory("operator"),
            {
                "code": "CAMX",
                "zone": "concourse",
                "retention_days": "120",
                "privacy_masked": "false",
                "installed_at": "2027-01-01T00:00:00Z",
            },
        )
    with pytest.raises(ValidationError, match="mask_note"):
        security.add_camera(
            ctx_factory("operator"),
            {
                "code": "CAMY",
                "zone": "concourse",
                "retention_days": "30",
                "privacy_masked": "true",
                "installed_at": "2027-01-01T00:00:00Z",
            },
        )


def test_footage_window_bounds(ctx_factory: Ctx) -> None:
    cam = camera(ctx_factory)
    with pytest.raises(ValidationError, match="at most 240 minutes"):
        request(ctx_factory, cam, footage_to="2027-02-01T23:00:00Z")
    with pytest.raises(ValidationError, match="must end before the request"):
        request(
            ctx_factory,
            cam,
            footage_from="2027-02-03T08:00:00Z",
            footage_to="2027-02-03T10:00:00Z",
        )
    with pytest.raises(ValidationError, match="name the subject"):
        request(ctx_factory, cam, legal_basis="subject_access")


def test_approve_disclose_and_refuse_paths(ctx_factory: Ctx) -> None:
    cam = camera(ctx_factory)
    entry = request(ctx_factory, cam)
    with pytest.raises(ConflictError, match="is requested"):
        security.disclose(
            ctx_factory("manager"), {"id": str(entry["id"]), "at": "2027-02-03T10:00:00Z"}
        )
    security.approve(
        ctx_factory("manager"),
        {"id": str(entry["id"]), "at": "2027-02-03T10:00:00Z", "decision_note": "warrant 44"},
    )
    disclosed = security.disclose(
        ctx_factory("manager"), {"id": str(entry["id"]), "at": "2027-02-03T11:00:00Z"}
    )
    assert disclosed["status"] == "disclosed"
    assert disclosed["disclosed_at"] == "2027-02-03T11:00:00Z"
    second = request(ctx_factory, cam)
    refused = security.refuse(
        ctx_factory("manager"),
        {"id": str(second["id"]), "at": "2027-02-03T12:00:00Z", "decision_note": "no basis"},
    )
    assert refused["decision_note"] == "no basis"


def test_fault_takes_camera_offline_until_restored(ctx_factory: Ctx) -> None:
    cam = camera(ctx_factory)
    fault = security.report_fault(
        ctx_factory("operator"),
        {
            "camera_id": str(cam["id"]),
            "reported_at": "2027-02-01T09:00:00Z",
            "symptom": "no signal",
            "severity": "critical",
        },
    )
    coverage = security.coverage(ctx_factory("viewer"), {"at": "2027-02-01T10:00:00Z"})
    assert coverage["critical_zones_blind"] == ["entrance", "plant_room", "box_office"]
    security.restore(
        ctx_factory("operator"), {"id": str(fault["id"]), "at": "2027-02-01T15:00:00Z"}
    )
    coverage = security.coverage(ctx_factory("viewer"), {"at": "2027-02-01T16:00:00Z"})
    assert coverage["by_zone"]["entrance"] == {"online": 1, "offline": 0}


def test_purge_due_and_permissions(ctx_factory: Ctx) -> None:
    camera(ctx_factory)
    due = security.purge_due(ctx_factory("manager"), {"at": "2027-03-15T00:00:00Z"})
    assert due[0]["code"] == "CAM1"
    assert due[0]["purge_before_days_ago"] == 43
    assert security.policy(ctx_factory("viewer"), {})["audio_recording"] is False
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "security approve")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "security fault")
