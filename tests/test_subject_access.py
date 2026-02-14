"""Subject access: identity gate, deadlines, extensions.

Split from the grouped unimported-slices suite so each slice
reads in its own file; assertions are unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import subject_access
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAY = datetime(2027, 5, 1, tzinfo=UTC)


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
