"""Slices no test imported before: progression, sharpening,
certifications, and subject access.

Each is asserted on the rule that makes it distinct: the strand
floor under an assessment, the measured hollow tolerance, a bad
issuer check suspending a verified certificate in the same
transaction, and disclosure refused until identity is verified.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import certifications, progression, sharpening, subject_access
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAY = datetime(2027, 5, 1, tzinfo=UTC)


def _coach(store: Store, name: str = "Coach Ada", level: int = 5) -> Record:
    return store.create(
        "coaches",
        {
            "name": name,
            "certified_level": level,
            "hourly_rate_cents": 6_000,
            "max_students": min(12, 4 + 2 * level),
        },
    )


def test_assessment_strand_floor_beats_average() -> None:
    assert progression.assessment_result(90, 90, 90) == "distinction"
    assert progression.assessment_result(85, 85, 85) == "distinction"
    assert progression.assessment_result(70, 70, 70) == "pass"
    assert progression.assessment_result(100, 100, 49) == "retry"
    assert progression.assessment_result(60, 60, 60) == "retry"
    with pytest.raises(ValidationError, match="technique_score must be 0-100"):
        progression.assessment_result(101, 50, 50)


def test_badge_needs_score_coach_level_and_uniqueness(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    with pytest.raises(ValidationError, match="at least 75"):
        progression.award_badge(store, "Sam Skater", 3, "edges", "2027-02-01T10:00:00Z", cid, 74)
    badge = progression.award_badge(
        store, "Sam Skater", 3, "edges", "2027-02-01T10:00:00Z", cid, 75
    )
    assert badge["status"] == "awarded"
    with pytest.raises(ConflictError, match="already holds"):
        progression.award_badge(store, "sam skater", 3, "edges", "2027-02-02T10:00:00Z", cid, 90)
    junior = _coach(store, "Coach Ben", level=2)
    with pytest.raises(ValidationError, match="certified to that level"):
        progression.award_badge(
            store, "Sam Skater", 4, "turns", "2027-02-03T10:00:00Z", int(junior["id"]), 90
        )
    store.transition("badge_awards", int(badge["id"]), "revoked")
    reawarded = progression.award_badge(
        store, "Sam Skater", 3, "edges", "2027-03-01T10:00:00Z", cid, 88
    )
    assert reawarded["status"] == "awarded"


def test_recorded_assessment_derives_result_and_summary(store: Store) -> None:
    coach = _coach(store)
    entry = progression.record_assessment(
        store, "Sam Skater", int(coach["id"]), 3, "2027-02-10T10:00:00Z", 90, 80, 85
    )
    assert entry["result"] == "distinction"
    assert entry["average_score"] == 85.0
    summary = progression.progression_summary(store, JAN, MAY)
    assert summary["assessments"] == 1
    assert summary["students_assessed"] == 1


def test_availability_windows_refuse_overlap_and_marathons(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    store.create(
        "coach_availability",
        {
            "coach_id": cid,
            "starts_at": "2027-02-01T08:00:00Z",
            "ends_at": "2027-02-01T12:00:00Z",
            "note": "",
        },
    )
    with pytest.raises(ConflictError, match="overlaps"):
        store.create(
            "coach_availability",
            {
                "coach_id": cid,
                "starts_at": "2027-02-01T11:00:00Z",
                "ends_at": "2027-02-01T13:00:00Z",
                "note": "",
            },
        )
    with pytest.raises(ValidationError, match="at most 12 hours"):
        store.create(
            "coach_availability",
            {
                "coach_id": cid,
                "starts_at": "2027-02-02T06:00:00Z",
                "ends_at": "2027-02-02T19:00:00Z",
                "note": "",
            },
        )


def test_progress_report_readiness_needs_three_verified(store: Store) -> None:
    coach = _coach(store)
    cid = int(coach["id"])
    for skill, score in (("glides", 80), ("stops", 76), ("edges", 79)):
        row = store.create(
            "skill_milestones",
            {
                "student_name": "Sam Skater",
                "coach_id": cid,
                "level": 3,
                "skill": skill,
                "score": score,
                "achieved_at": "2027-02-01T10:00:00Z",
            },
        )
        store.transition("skill_milestones", int(row["id"]), "verified")
    rows = store.list("skill_milestones")
    report = progression.progress_report("Sam Skater", rows)
    assert report["ready_for_assessment"] is True
    assert report["next_level"] == 4
    assert report["average_score_at_level"] == 78.33
    thin = progression.progress_report("Sam Skater", rows[:2])
    assert thin["ready_for_assessment"] is False
    assert thin["next_level"] is None


def test_sharpening_quote_surcharge_and_promise() -> None:
    assert sharpening.quote_cents("hockey", "standard") == 1_200
    assert sharpening.quote_cents("figure", "express") == 2_200
    assert sharpening.quote_cents("goalie", "profile") == 3_800
    assert sharpening.promised_for("express", "2027-02-01T09:00:00Z") == "2027-02-01T13:00:00Z"
    with pytest.raises(ValidationError, match="unknown"):
        sharpening.quote_cents("hockey", "overnight")


def test_measurement_tolerances_are_exact() -> None:
    assert sharpening.measurement_result(100, 110, 900, 2) == "pass"
    assert sharpening.measurement_result(100, 111, 900, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 799, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 1001, 0) == "fail"
    assert sharpening.measurement_result(100, 100, 900, 3) == "fail"


def _order(store: Store, skate_type: str = "hockey", hollow: int = 100) -> Record:
    return store.create(
        "sharpening_orders",
        {
            "customer_name": "Casey Customer",
            "skate_type": skate_type,
            "hollow_radius_tenths_mm": hollow,
            "service": "standard",
            "deposit_cents": 500,
            "received_at": "2027-02-01T09:00:00Z",
            "notes": "",
        },
    )


def test_goalie_hollow_and_deposit_rules(store: Store) -> None:
    with pytest.raises(ValidationError, match="goalie hollow"):
        _order(store, "goalie", 90)
    order = _order(store)
    assert order["price_cents"] == 1_200
    assert order["promised_at"] == "2027-02-03T09:00:00Z"
    assert sharpening.refund_for(order) == 500
    with pytest.raises(ValidationError, match="may not pass the price"):
        store.create(
            "sharpening_orders",
            {
                "customer_name": "Big Deposit",
                "skate_type": "hockey",
                "hollow_radius_tenths_mm": 100,
                "service": "standard",
                "deposit_cents": 1_201,
                "received_at": "2027-02-01T09:00:00Z",
                "notes": "",
            },
        )


def test_measure_then_free_rework_inside_guarantee(store: Store) -> None:
    order = _order(store)
    oid = int(order["id"])
    with pytest.raises(ConflictError, match="nothing to measure"):
        sharpening.measure_blade(store, oid, "2027-02-01T10:00:00Z", "Tech One", 100, 900, 0)
    store.transition("sharpening_orders", oid, "in_progress")
    measured = sharpening.measure_blade(store, oid, "2027-02-01T12:00:00Z", "Tech One", 115, 900, 0)
    assert measured["result"] == "fail"
    store.transition("sharpening_orders", oid, "ready", {"ready_at": "2027-02-02T09:00:00Z"})
    rework = sharpening.report_rework(store, oid, "2027-02-08T09:00:00Z", "wrong_hollow")
    assert rework["charge_cents"] == 0
    assert rework["redo_due_at"] == "2027-02-09T09:00:00Z"
    with pytest.raises(ConflictError, match="already has open rework"):
        sharpening.report_rework(store, oid, "2027-02-08T10:00:00Z", "burrs")
    done = sharpening.complete_rework(
        store, int(rework["id"]), datetime(2027, 2, 9, 10, tzinfo=UTC)
    )
    assert done["status"] == "done"
    assert done["late"] is True
    summary = sharpening.quality_summary(store, JAN, MAY)
    assert summary["measurements"] == 1
    assert summary["failed"] == 1
    assert summary["rework_open"] == 0


def test_rework_after_guarantee_is_a_new_order(store: Store) -> None:
    order = _order(store)
    oid = int(order["id"])
    store.transition("sharpening_orders", oid, "in_progress")
    store.transition("sharpening_orders", oid, "ready", {"ready_at": "2027-02-02T09:00:00Z"})
    with pytest.raises(ConflictError, match="guarantee is 7 days"):
        sharpening.report_rework(store, oid, "2027-02-10T09:00:00Z", "uneven_edges")


def _certificate(store: Store, coach_id: int, kind: str = "first_aid", level: int = 0) -> Record:
    return store.create(
        "coach_certifications",
        {
            "coach_id": coach_id,
            "kind": kind,
            "level": level,
            "certificate_number": f"CERT-{kind}",
            "issued_at": "2027-01-15T09:00:00Z",
        },
    )


def test_certificate_expiry_computed_by_kind(store: Store) -> None:
    assert certifications.expiry_for("concussion", "2027-01-15T09:00:00Z") == (
        "2028-01-15T09:00:00Z"
    )
    coach = _coach(store)
    cert = _certificate(store, int(coach["id"]))
    assert cert["expires_at"] == "2029-01-14T09:00:00Z"
    with pytest.raises(ValidationError, match="unknown certification kind"):
        certifications.expiry_for("astrology", "2027-01-15T09:00:00Z")
    with pytest.raises(ValidationError, match="carries no level"):
        _certificate(store, int(coach["id"]), "safeguarding", level=3)


def test_renewal_opens_ninety_days_before_expiry(store: Store) -> None:
    coach = _coach(store)
    _certificate(store, int(coach["id"]))
    with pytest.raises(ConflictError, match="renewal opens"):
        store.create(
            "coach_certifications",
            {
                "coach_id": int(coach["id"]),
                "kind": "first_aid",
                "level": 0,
                "certificate_number": "CERT-early",
                "issued_at": "2028-06-01T09:00:00Z",
            },
        )


def test_bad_issuer_check_suspends_verified_certificate(store: Store) -> None:
    coach = _coach(store)
    cert = _certificate(store, int(coach["id"]), "coaching_level", level=5)
    cid = int(cert["id"])
    store.transition("coach_certifications", cid, "verified")
    audit = certifications.evidence_audit(store)
    assert audit["verified_without_document"] == [cid]
    assert audit["verified_without_confirmed_check"] == [cid]
    document = certifications.file_document(
        store, cid, "scan", "SCAN-1", "2027-01-20T09:00:00Z", "manager-one"
    )
    assert document["status"] == "filed"
    with pytest.raises(ConflictError, match="already filed"):
        certifications.file_document(
            store, cid, "scan", "SCAN-1", "2027-01-21T09:00:00Z", "manager-one"
        )
    check = certifications.record_check(
        store, cid, "2027-02-01T09:00:00Z", "manager-one", "issuer_portal", "not_found"
    )
    assert check["certificate_suspended"] is True
    assert store.get("coach_certifications", cid)["status"] == "suspended"
    audit = certifications.evidence_audit(store)
    assert audit["verified_without_document"] == []
    assert audit["checks_by_outcome"]["not_found"] == 1


def test_subject_access_deadline_and_identity_gate(store: Store) -> None:
    assert subject_access.deadline_for("2027-01-01T09:00:00Z") == "2027-01-31T09:00:00Z"
    assert subject_access.days_left("2027-01-31T09:00:00Z", "2027-01-21T09:00:00Z") == 10
    request = subject_access.lodge_request(
        store, "Robin Requester", "access", "2027-01-01T09:00:00Z"
    )
    rid = int(request["id"])
    assert request["deadline_at"] == "2027-01-31T09:00:00Z"
    with pytest.raises(ConflictError, match="identity is not verified"):
        subject_access.fulfil_request(
            store, rid, "2027-01-20T09:00:00Z", 42, "secure_link", "admin-one"
        )
    verified = subject_access.verify_identity(store, rid, "2027-01-10T09:00:00Z")
    assert verified["status"] == "in_progress"
    done = subject_access.fulfil_request(
        store, rid, "2027-02-05T09:00:00Z", 42, "secure_link", "admin-one"
    )
    assert done["late"] is True
    assert done["days_left"] == -5
    assert store.get("subject_requests", rid)["status"] == "fulfilled"


def test_subject_access_extension_ceiling_and_refusal_ground(store: Store) -> None:
    request = subject_access.lodge_request(
        store, "Robin Requester", "erasure", "2027-01-01T09:00:00Z"
    )
    rid = int(request["id"])
    extended = subject_access.extend_deadline(
        store, rid, "2027-01-20T09:00:00Z", "2027-03-15T09:00:00Z", "complex archive search"
    )
    assert extended["deadline_at"] == "2027-03-15T09:00:00Z"
    with pytest.raises(ValidationError, match="90-day ceiling"):
        subject_access.extend_deadline(
            store, rid, "2027-02-01T09:00:00Z", "2027-04-15T09:00:00Z", "more time please"
        )
    with pytest.raises(ValidationError, match="exemption must be one of"):
        subject_access.refuse_request(store, rid, "too_hard", "2027-02-02T09:00:00Z")
    refused = subject_access.refuse_request(store, rid, "legal_hold", "2027-02-02T09:00:00Z")
    assert refused["status"] == "refused"
    assert refused["exemption"] == "legal_hold"


def test_subject_access_overdue_and_summary(store: Store) -> None:
    subject_access.lodge_request(store, "Late One", "access", "2027-01-01T09:00:00Z")
    subject_access.lodge_request(store, "Fresh One", "portability", "2027-02-20T09:00:00Z")
    overdue = subject_access.overdue_requests(store, datetime(2027, 2, 15, 9, tzinfo=UTC))
    assert len(overdue) == 1
    assert overdue[0]["days_overdue"] == 15
    summary = subject_access.request_summary(store, JAN, MAY)
    assert summary["received"] == 2
    assert summary["by_kind"]["access"] == 1
    assert summary["by_kind"]["portability"] == 1


def test_unimported_slice_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "certifications requirements")
    require_permission(ctx_factory("viewer").actor, "sharpening quote")
    require_permission(ctx_factory("viewer").actor, "subjectaccess catalogue")
    for command in ("certifications list", "sharpening quality-summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("manager").actor, "subjectaccess requests")
    require_permission(ctx_factory("admin").actor, "subjectaccess requests")
