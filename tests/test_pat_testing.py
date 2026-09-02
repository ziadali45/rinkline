"""PAT: computed verdicts, quarantine, repairs, retest clocks.

Milliohms and megohms are asserted at the exact limit; a repair
record alone must never release a quarantined appliance.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import pat_testing as pat
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def appliance(ctx: Ctx, cls: str = "class_i", band: str = "high") -> Record:
    return pat.add_appliance(
        ctx("manager"),
        {
            "asset_tag": "PAT-001",
            "description": "kettle",
            "location": "cafe",
            "appliance_class": cls,
            "risk_band": band,
        },
    )


def run_appliance_test(ctx: Ctx, row: Record, **over: str) -> Record:
    values = {
        "appliance_id": str(row["id"]),
        "tested_at": "2027-02-01T10:00:00Z",
        "earth_milliohms": "80",
        "insulation_megohms": "10",
        "lead_length_m": "1",
    }
    values.update(over)
    return pat.test(ctx("operator"), values)


def test_verdict_limits_exact_at_boundaries() -> None:
    assert pat.earth_limit_milliohms(3) == 130
    assert pat.earth_limit_milliohms(0) == 100
    assert pat.verdict("class_i", 130, 1, 3) == "pass"
    assert pat.verdict("class_i", 131, 5, 3) == "fail"
    assert pat.verdict("class_i", 50, 0, 3) == "fail"
    assert pat.verdict("class_ii", 9999, 2, 0) == "pass"
    assert pat.verdict("class_ii", 0, 1, 0) == "fail"
    assert pat.verdict("class_iii", 9999, 1, 0) == "pass"
    assert pat.failure_reasons("class_i", 400, 0, 1) == ["insulation", "earth_continuity"]
    assert pat.failure_reasons("class_i", 80, 10, 1) == []
    assert pat.retest_due("2027-01-01T00:00:00Z", "high") == "2027-06-30T00:00:00Z"
    assert pat.retest_due("2027-01-01T00:00:00Z", "standard") == "2028-12-21T00:00:00Z"
    with pytest.raises(ValidationError, match="unknown risk band"):
        pat.retest_due("2027-01-01T00:00:00Z", "whenever")


def test_failure_quarantines_and_pass_releases(ctx_factory: Ctx, store: Store) -> None:
    row = appliance(ctx_factory)
    failed = run_appliance_test(ctx_factory, row, earth_milliohms="400")
    assert failed["verdict"] == "fail"
    assert failed["failure_reasons"] == ["earth_continuity"]
    assert failed["earth_limit_milliohms"] == 110
    assert store.get("pat_appliances", int(row["id"]))["status"] == "quarantined"
    passed = run_appliance_test(ctx_factory, row, tested_at="2027-02-03T10:00:00Z")
    assert passed["verdict"] == "pass"
    current = store.get("pat_appliances", int(row["id"]))
    assert current["status"] == "in_service"
    assert current["next_due_at"] == "2027-08-02T10:00:00Z"


def test_repair_alone_never_releases_quarantine(ctx_factory: Ctx, store: Store) -> None:
    row = appliance(ctx_factory)
    with pytest.raises(ConflictError, match="only for quarantined"):
        pat.add_repair(
            ctx_factory("manager"),
            {
                "appliance_id": str(row["id"]),
                "opened_at": "2027-02-01T11:00:00Z",
                "fault": "frayed lead",
            },
        )
    run_appliance_test(ctx_factory, row, earth_milliohms="400")
    repair = pat.add_repair(
        ctx_factory("manager"),
        {
            "appliance_id": str(row["id"]),
            "opened_at": "2027-02-01T11:00:00Z",
            "fault": "frayed lead",
        },
    )
    done = pat.repair_complete(
        ctx_factory("manager"),
        {"id": str(repair["id"]), "repaired_at": "2027-02-02T11:00:00Z", "cost_cents": "2500"},
    )
    assert done["status"] == "done"
    assert done["release_needs_retest"] is True
    assert store.get("pat_appliances", int(row["id"]))["status"] == "quarantined"
    run_appliance_test(ctx_factory, row, tested_at="2027-02-03T10:00:00Z")
    assert store.get("pat_appliances", int(row["id"]))["status"] == "in_service"


def test_forged_verdict_is_refused(store: Store, ctx_factory: Ctx) -> None:
    row = appliance(ctx_factory)
    with pytest.raises(ValidationError, match="verdict must be the computed fail"):
        store.create(
            "pat_tests",
            {
                "appliance_id": row["id"],
                "tested_at": "2027-02-01T10:00:00Z",
                "tester": "operator-one",
                "earth_milliohms": 400,
                "insulation_megohms": 10,
                "lead_length_m": 1,
                "verdict": "pass",
            },
        )


def test_overdue_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = appliance(ctx_factory)
    run_appliance_test(ctx_factory, row, tested_at="2027-01-01T10:00:00Z", earth_milliohms="50")
    overdue = pat.overdue_appliances(store, datetime(2027, 8, 1, tzinfo=UTC))
    assert [item["asset_tag"] for item in overdue] == ["PAT-001"]
    assert overdue[0]["days_overdue"] == 31
    report = pat.pat_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 12, 31, tzinfo=UTC)
    )
    assert report["passes"] == 1
    assert report["pass_rate_pct"] == 100
    assert report["by_risk_band"] == {"high": 1, "standard": 0, "low": 0}
    assert report["in_service"] == 1


def test_sensitive_pat_commands_need_manager(ctx_factory: Ctx) -> None:
    for command in ("pat appliances", "pat repairs", "pat repair-complete", "pat summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "pat test")
    require_permission(ctx_factory("viewer").actor, "pat overdue")
