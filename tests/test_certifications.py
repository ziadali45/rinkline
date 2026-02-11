"""Certifications: expiry, renewal window, issuer checks.

Split from the grouped unimported-slices suite so each slice
reads in its own file; assertions are unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import certifications
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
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
