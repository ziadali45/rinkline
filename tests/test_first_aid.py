"""First aid: supply atomicity, follow-up discipline, patient privacy."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import first_aid
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def add_supply(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "name": "Sterile dressing",
        "unit": "each",
        "stock": "10",
        "reorder_level": "3",
        "expires_at": "2027-12-31T00:00:00Z",
    }
    args.update(overrides)
    return first_aid.add_supply(ctx("manager"), args)


def log(ctx: Ctx, **overrides: str) -> Record:
    args = {
        "patient_name": "Sam Skater",
        "treated_at": "2027-01-10T10:00:00Z",
        "treatment": "cut",
    }
    args.update(overrides)
    return first_aid.log_treatment(ctx("operator"), args)


def test_follow_up_defaults_for_serious_treatments() -> None:
    assert (
        first_aid.follow_up_for("head_injury", "2027-01-10T10:00:00Z", None)
        == "2027-01-11T10:00:00Z"
    )
    assert (
        first_aid.follow_up_for("fracture_suspected", "2027-01-10T10:00:00Z", None)
        == "2027-01-13T10:00:00Z"
    )
    assert first_aid.follow_up_for("cut", "2027-01-10T10:00:00Z", None) is None
    with pytest.raises(ValidationError, match="must be after treated_at"):
        first_aid.follow_up_for("cut", "2027-01-10T10:00:00Z", "2027-01-10T09:00:00Z")


def test_treatment_consumes_supply_atomically(ctx_factory: Ctx) -> None:
    supply = add_supply(ctx_factory)
    entry = log(ctx_factory, supply_id=str(supply["id"]), supply_units="2", treatment="head_injury")
    assert entry["responder_name"] == "operator-one"
    assert entry["follow_up_at"] == "2027-01-11T10:00:00Z"
    assert entry["supply_stock_after"] == 8
    with pytest.raises(ConflictError, match="only 8 x"):
        log(ctx_factory, supply_id=str(supply["id"]), supply_units="9")
    with pytest.raises(ValidationError, match="needs a supply_id"):
        log(ctx_factory, supply_units="1")


def test_expired_supply_refused_and_swept(ctx_factory: Ctx) -> None:
    supply = add_supply(ctx_factory, expires_at="2027-01-01T00:00:00Z")
    with pytest.raises(ConflictError, match="expired at"):
        log(ctx_factory, supply_id=str(supply["id"]), supply_units="1")
    swept = first_aid.sweep_expired(ctx_factory("operator"), {"at": "2027-01-10T00:00:00Z"})
    assert [row["id"] for row in swept] == [supply["id"]]
    assert swept[0]["status"] == "expired"


def test_due_list_hides_names_and_follow_up_closes(ctx_factory: Ctx) -> None:
    entry = log(ctx_factory, treatment="head_injury")
    due = first_aid.follow_ups_due(ctx_factory("operator"), {"at": "2027-01-12T10:00:00Z"})
    assert len(due) == 1
    assert due[0]["id"] == entry["id"]
    assert due[0]["hours_overdue"] == 24.0
    assert "patient_name" not in due[0]
    done = first_aid.record_follow_up(
        ctx_factory("operator"),
        {"id": str(entry["id"]), "at": "2027-01-12T11:00:00Z", "outcome": "referred"},
    )
    assert done["status"] == "referred"
    assert done["was_overdue"] is True
    assert first_aid.follow_ups_due(ctx_factory("operator"), {"at": "2027-01-13T10:00:00Z"}) == []


def test_low_stock_expiring_and_summary(ctx_factory: Ctx) -> None:
    add_supply(ctx_factory, stock="2")
    add_supply(
        ctx_factory,
        name="Cold pack",
        unit="pack",
        stock="20",
        reorder_level="5",
        expires_at="2027-02-01T00:00:00Z",
    )
    low = first_aid.low_stock(ctx_factory("operator"), {})
    assert [row["name"] for row in low] == ["Sterile dressing"]
    expiring = first_aid.expiring_supplies(
        ctx_factory("operator"), {"at": "2027-01-10T00:00:00Z", "days": "30"}
    )
    assert [row["name"] for row in expiring] == ["Cold pack"]
    assert expiring[0]["days_left"] == 22
    log(ctx_factory)
    log(ctx_factory, treatment="sprain", patient_name="Jo Skater")
    summary = first_aid.treatment_summary(
        ctx_factory("manager"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary["treatments"] == 2
    assert summary["by_treatment"] == {"cut": 1, "sprain": 1}
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "firstaid logs")
