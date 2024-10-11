"""PAT: computed verdicts, quarantine, retest clocks."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import pat_testing
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def appliance(ctx: Ctx, cls: str = "class_i", band: str = "high") -> Record:
    return pat_testing.add_appliance(
        ctx("manager"),
        {
            "asset_tag": "PAT-001",
            "description": "kettle",
            "location": "cafe",
            "appliance_class": cls,
            "risk_band": band,
        },
    )


def test_verdict_limits_exact() -> None:
    assert pat_testing.earth_limit_milliohms(3) == 130
    assert pat_testing.verdict("class_i", 130, 1, 3) == "pass"
    assert pat_testing.verdict("class_i", 131, 5, 3) == "fail"
    assert pat_testing.verdict("class_i", 50, 0, 3) == "fail"
    assert pat_testing.verdict("class_ii", 9999, 2, 0) == "pass"
    assert pat_testing.verdict("class_ii", 0, 1, 0) == "fail"
    assert pat_testing.retest_due("2027-01-01T00:00:00Z", "high") == "2027-06-30T00:00:00Z"


def test_failure_quarantines_and_pass_releases(ctx_factory: Ctx) -> None:
    row = appliance(ctx_factory)
    failed = pat_testing.test(
        ctx_factory("operator"),
        {
            "appliance_id": str(row["id"]),
            "tested_at": "2027-02-01T10:00:00Z",
            "earth_milliohms": "400",
            "insulation_megohms": "10",
            "lead_length_m": "1",
        },
    )
    assert failed["verdict"] == "fail"
    current = ctx_factory("manager").store.get("pat_appliances", int(row["id"]))
    assert current["status"] == "quarantined"
    passed = pat_testing.test(
        ctx_factory("operator"),
        {
            "appliance_id": str(row["id"]),
            "tested_at": "2027-02-03T10:00:00Z",
            "earth_milliohms": "80",
            "insulation_megohms": "10",
            "lead_length_m": "1",
        },
    )
    assert passed["verdict"] == "pass"
    current = ctx_factory("manager").store.get("pat_appliances", int(row["id"]))
    assert current["status"] == "in_service"
    assert current["next_due_at"] == "2027-08-02T10:00:00Z"


def test_overdue_and_summary(ctx_factory: Ctx) -> None:
    row = appliance(ctx_factory)
    pat_testing.test(
        ctx_factory("operator"),
        {
            "appliance_id": str(row["id"]),
            "tested_at": "2027-01-01T10:00:00Z",
            "earth_milliohms": "50",
            "insulation_megohms": "10",
        },
    )
    overdue = pat_testing.overdue(ctx_factory("viewer"), {"at": "2027-08-01T00:00:00Z"})
    assert [item["asset_tag"] for item in overdue] == ["PAT-001"]
    report = pat_testing.summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-12-31T00:00:00Z"}
    )
    assert report["passes"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("viewer").actor, "pat test")
