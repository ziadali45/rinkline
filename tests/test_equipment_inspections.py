"""Equipment inspections: derived results, quarantine, due dates."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import equipment, equipment_inspections
from rinkline.auth import Actor
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def add_item(ctx: Ctx, tag: str = "EDG-01") -> Record:
    return equipment.add_item(
        ctx("manager"),
        {
            "asset_tag": tag,
            "name": "Ice edger",
            "category": "edger",
            "location": "plant room",
            "purchase_price_cents": "250000",
            "purchased_at": "2026-06-01T09:00:00Z",
            "service_interval_days": "90",
        },
    )


def inspect(ctx: Ctx, item: Record, score: str, at: str = "2027-01-10T09:00:00Z") -> Record:
    return equipment_inspections.inspect_equipment(
        ctx("operator"),
        {"equipment_id": str(item["id"]), "inspected_at": at, "checklist_score": score},
    )


def test_result_derived_from_score_exactly() -> None:
    assert equipment_inspections.result_for_score(100) == "pass"
    assert equipment_inspections.result_for_score(80) == "pass"
    assert equipment_inspections.result_for_score(79) == "advisory"
    assert equipment_inspections.result_for_score(60) == "advisory"
    assert equipment_inspections.result_for_score(59) == "fail"
    with pytest.raises(ValidationError, match="0-100"):
        equipment_inspections.result_for_score(101)


def test_passing_inspection_recorded_with_inspector(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    entry = inspect(ctx_factory, item, "92")
    assert entry["result"] == "pass"
    assert entry["status"] == "recorded"
    assert entry["inspector_name"] == "operator-one"
    assert entry["asset_status"] == "in_service"
    assert entry["asset_tag"] == "EDG-01"


def test_failing_inspection_quarantines_asset(ctx_factory: Ctx, store: Store) -> None:
    item = add_item(ctx_factory)
    equipment_inspections.checkout(
        ctx_factory("operator"),
        {"id": str(item["id"]), "to": "Sam", "at": "2027-01-09T09:00:00Z", "days": "3"},
    )
    entry = inspect(ctx_factory, item, "41")
    assert entry["result"] == "fail"
    assert entry["status"] == "action_required"
    assert entry["asset_status"] == "maintenance"
    after = store.get("equipment_items", int(item["id"]))
    assert after["status"] == "maintenance"
    assert after["checked_out_to"] is None


def test_advisory_clears_only_after_a_pass(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    advisory = inspect(ctx_factory, item, "70")
    assert advisory["result"] == "advisory"
    assert advisory["asset_status"] == "in_service"
    with pytest.raises(ConflictError, match="passing inspection is needed"):
        equipment_inspections.clear_inspection(ctx_factory("manager"), {"id": str(advisory["id"])})
    inspect(ctx_factory, item, "88", at="2027-01-12T09:00:00Z")
    cleared = equipment_inspections.clear_inspection(
        ctx_factory("manager"), {"id": str(advisory["id"])}
    )
    assert cleared["status"] == "cleared"


def test_inspections_due_from_purchase_then_last_check(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    due = equipment_inspections.inspections_due(
        ctx_factory("operator"), {"at": "2026-09-15T09:00:00Z"}
    )
    assert [row["asset_tag"] for row in due] == ["EDG-01"]
    assert due[0]["inspection_due_at"] == "2026-08-30T09:00:00Z"
    assert due[0]["days_overdue"] == 16
    inspect(ctx_factory, item, "90", at="2026-09-15T10:00:00Z")
    assert (
        equipment_inspections.inspections_due(
            ctx_factory("operator"), {"at": "2026-10-01T09:00:00Z"}
        )
        == []
    )


def test_summary_and_permissions(ctx_factory: Ctx) -> None:
    item = add_item(ctx_factory)
    inspect(ctx_factory, item, "90", at="2027-01-10T09:00:00Z")
    inspect(ctx_factory, item, "70", at="2027-01-11T09:00:00Z")
    inspect(ctx_factory, item, "40", at="2027-01-12T09:00:00Z")
    summary = equipment_inspections.inspection_summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["inspections"] == 3
    assert summary["by_result"] == {"pass": 1, "advisory": 1, "fail": 1}
    assert summary["open_findings"] == 2
    assert summary["average_score"] == 66.67
    assert summary["fail_rate"] == 0.3333
    assert not Actor(id=1, name="ola", role="operator").can("equipment inspection-summary")
    assert Actor(id=2, name="mia", role="manager").can("equipment inspection-clear")
