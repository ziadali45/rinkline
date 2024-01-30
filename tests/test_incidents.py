"""Incidents slice: severity rules, escalation floor, resolution note."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import incidents
from rinkline.commands import Context
from rinkline.errors import ConflictError, NotFoundError, TransitionError, ValidationError
from rinkline.store import Record


def report(
    ctx_factory: Callable[[str], Context], severity: str = "2", sheet: Record | None = None
) -> Record:
    args = {
        "category": "fall",
        "severity": severity,
        "description": "Skater fell near the boards and hurt a wrist.",
    }
    if sheet is not None:
        args["sheet_id"] = str(sheet["id"])
    return incidents.report(ctx_factory("operator"), args)


def test_severe_incident_forces_follow_up(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    minor = report(ctx_factory, severity="2", sheet=sheet)
    assert minor["follow_up_required"] == 0
    assert minor["reported_by"] == "operator-one"
    severe = report(ctx_factory, severity="4", sheet=sheet)
    assert severe["follow_up_required"] == 1  # forced, not ticked


def test_report_validation(ctx_factory: Callable[[str], Context]) -> None:
    with pytest.raises(ValidationError, match="severity must be <= 5"):
        report(ctx_factory, severity="6")
    with pytest.raises(ValidationError, match="at least 10 characters"):
        incidents.report(
            ctx_factory("operator"), {"category": "fall", "severity": "1", "description": "fell"}
        )
    with pytest.raises(NotFoundError):
        incidents.report(
            ctx_factory("operator"),
            {
                "sheet_id": "999",
                "category": "fall",
                "severity": "1",
                "description": "A sufficiently detailed description.",
            },
        )


def test_triage_stamps_who_picked_it_up(ctx_factory: Callable[[str], Context]) -> None:
    incident = report(ctx_factory)
    triaged = incidents.triage(ctx_factory("operator"), {"id": str(incident["id"])})
    assert triaged["status"] == "triaged"
    assert triaged["triaged_by"] == "operator-one"


def test_escalation_needs_severity_three(ctx_factory: Callable[[str], Context]) -> None:
    minor = report(ctx_factory, severity="2")
    with pytest.raises(ConflictError, match="handled at triage"):
        incidents.escalate(ctx_factory("manager"), {"id": str(minor["id"])})
    serious = report(ctx_factory, severity="3")
    escalated = incidents.escalate(ctx_factory("manager"), {"id": str(serious["id"])})
    assert escalated["status"] == "escalated"


def test_resolve_demands_a_real_note(ctx_factory: Callable[[str], Context]) -> None:
    incident = report(ctx_factory)
    incidents.triage(ctx_factory("operator"), {"id": str(incident["id"])})
    with pytest.raises(ValidationError, match="resolution_note"):
        incidents.resolve(
            ctx_factory("operator"), {"id": str(incident["id"]), "resolution_note": "done"}
        )
    resolved = incidents.resolve(
        ctx_factory("operator"),
        {"id": str(incident["id"]), "resolution_note": "First aid given; skater left walking."},
    )
    assert resolved["status"] == "resolved"
    with pytest.raises(TransitionError, match="final"):
        incidents.triage(ctx_factory("operator"), {"id": str(incident["id"])})


def test_list_filters_by_status_and_severity(ctx_factory: Callable[[str], Context]) -> None:
    report(ctx_factory, severity="1")
    serious = report(ctx_factory, severity="5")
    incidents.triage(ctx_factory("operator"), {"id": str(serious["id"])})
    assert len(incidents.list_incidents(ctx_factory("viewer"), {})) == 2
    severe_only = incidents.list_incidents(ctx_factory("viewer"), {"min_severity": "4"})
    assert [row["id"] for row in severe_only] == [serious["id"]]
    triaged = incidents.list_incidents(ctx_factory("viewer"), {"status": "triaged"})
    assert [row["id"] for row in triaged] == [serious["id"]]
