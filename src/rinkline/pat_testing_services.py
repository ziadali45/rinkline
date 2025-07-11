"""Service layer for pat_testing: specs, pure rules, and domain logic.

Split from ``pat_testing`` (portable appliance testing: pass limits
are numbers, not opinions) so the declarative half reads separately
from the CLI
wiring; ``pat_testing`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

CLASSES = ("class_i", "class_ii", "class_iii")
RISK_BANDS = ("high", "standard", "low")
RETEST_MONTHS = {"high": 6, "standard": 24, "low": 48}
EARTH_LIMIT_MILLIOHMS = 100
LEAD_ALLOWANCE_PER_METRE = 10
INSULATION_LIMIT_MEGOHMS = {"class_i": 1, "class_ii": 2, "class_iii": 1}


def earth_limit_milliohms(lead_length_m: int) -> int:
    """Earth continuity limit including the per-metre lead allowance."""
    if lead_length_m < 0:
        raise ValidationError("lead_length_m must not be negative")
    return EARTH_LIMIT_MILLIOHMS + lead_length_m * LEAD_ALLOWANCE_PER_METRE


def verdict(
    appliance_class: str, earth_milliohms: int, insulation_megohms: int, lead_length_m: int
) -> str:
    """Computed pass/fail from readings against class limits."""
    if appliance_class not in INSULATION_LIMIT_MEGOHMS:
        raise ValidationError(f"unknown appliance class {appliance_class!r}")
    if insulation_megohms < INSULATION_LIMIT_MEGOHMS[appliance_class]:
        return "fail"
    if appliance_class == "class_i" and earth_milliohms > earth_limit_milliohms(lead_length_m):
        return "fail"
    return "pass"


def failure_reasons(
    appliance_class: str, earth_milliohms: int, insulation_megohms: int, lead_length_m: int
) -> list[str]:
    """Which limits failed, named exactly for the quarantine tag."""
    reasons: list[str] = []
    if insulation_megohms < INSULATION_LIMIT_MEGOHMS[appliance_class]:
        reasons.append("insulation")
    if appliance_class == "class_i" and earth_milliohms > earth_limit_milliohms(lead_length_m):
        reasons.append("earth_continuity")
    return reasons


def retest_due(tested_at: str, risk_band: str) -> str:
    """Next test due date from the risk band interval, explicit."""
    if risk_band not in RETEST_MONTHS:
        raise ValidationError(f"unknown risk band {risk_band!r}")
    days = RETEST_MONTHS[risk_band] * 30
    return format_ts(parse_ts(tested_at, "tested_at") + timedelta(days=days))


def _validate_appliance(_store: Store, values: Record) -> None:
    if not str(values["asset_tag"]).strip():
        raise ValidationError("asset_tag must not be blank")


def _validate_test(store: Store, values: Record) -> None:
    appliance = store.get("pat_appliances", int(values["appliance_id"]))
    if appliance["status"] == "retired" and "id" not in values:
        raise ConflictError(f"appliance {appliance['asset_tag']} is retired")
    expected = verdict(
        str(appliance["appliance_class"]),
        int(values["earth_milliohms"]),
        int(values["insulation_megohms"]),
        int(values["lead_length_m"]),
    )
    if values["verdict"] != expected:
        raise ValidationError(f"verdict must be the computed {expected}")


def _validate_repair(store: Store, values: Record) -> None:
    appliance = store.get("pat_appliances", int(values["appliance_id"]))
    if appliance["status"] != "quarantined" and "id" not in values:
        raise ConflictError("repairs open only for quarantined appliances")
    if values.get("repaired_at") and parse_ts(str(values["repaired_at"])) < parse_ts(
        str(values["opened_at"])
    ):
        raise ValidationError("repaired_at cannot pass before opened_at")


APPLIANCE_SPEC = spec(
    "pat_appliances",
    asset_tag=text(max_length=30),
    description=text(max_length=80),
    location=text(max_length=60),
    appliance_class=text(choices=CLASSES),
    risk_band=text(choices=RISK_BANDS),
    next_due_at=stamp(required=False),
    status=status("in_service", ("in_service", "quarantined", "retired")),
    unique=("asset_tag",),
    transitions={
        "in_service": ("quarantined", "retired"),
        "quarantined": ("in_service", "retired"),
    },
    validate=_validate_appliance,
)

TEST_SPEC = spec(
    "pat_tests",
    appliance_id=ref(),
    tested_at=stamp(),
    tester=text(max_length=60),
    earth_milliohms=count(maximum=100_000, default=0),
    insulation_megohms=count(maximum=100_000),
    lead_length_m=count(maximum=100, default=0),
    verdict=text(choices=("pass", "fail")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_test,
)

REPAIR_SPEC = spec(
    "pat_repairs",
    appliance_id=ref(),
    opened_at=stamp(),
    fault=text(max_length=120),
    cost_cents=money(default=0),
    repaired_at=stamp(required=False),
    status=status("open", ("open", "done", "written_off")),
    transitions={"open": ("done", "written_off")},
    validate=_validate_repair,
)

SPECS = {s.table: s for s in (APPLIANCE_SPEC, TEST_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def test_appliance(
    store: Store,
    appliance_id: int,
    tested_at: str,
    earth_milliohms: int,
    insulation_megohms: int,
    lead_length_m: int,
    tester: str,
) -> Record:
    """Test an appliance; verdict computed, failure quarantines it."""
    appliance = store.get("pat_appliances", appliance_id)
    parse_ts(tested_at, "tested_at")
    result = verdict(
        str(appliance["appliance_class"]), earth_milliohms, insulation_megohms, lead_length_m
    )
    with store.transaction():
        entry = store.create(
            "pat_tests",
            {
                "appliance_id": appliance["id"],
                "tested_at": tested_at,
                "tester": tester,
                "earth_milliohms": earth_milliohms,
                "insulation_megohms": insulation_megohms,
                "lead_length_m": lead_length_m,
                "verdict": result,
            },
        )
        if result == "fail" and appliance["status"] == "in_service":
            store.transition("pat_appliances", int(appliance["id"]), "quarantined")
        if result == "pass":
            changes: Record = {"next_due_at": retest_due(tested_at, str(appliance["risk_band"]))}
            if appliance["status"] == "quarantined":
                changes["status"] = "in_service"
            store.update("pat_appliances", int(appliance["id"]), changes)
    entry["asset_tag"] = appliance["asset_tag"]
    entry["failure_reasons"] = failure_reasons(
        str(appliance["appliance_class"]), earth_milliohms, insulation_megohms, lead_length_m
    )
    entry["earth_limit_milliohms"] = earth_limit_milliohms(lead_length_m)
    return entry


def overdue_appliances(store: Store, at: datetime) -> list[Record]:
    """In-service appliances past their retest date at ``at``."""
    rows: list[Record] = []
    for appliance in store.list("pat_appliances", where={"status": "in_service"}):
        due = appliance.get("next_due_at")
        if due and parse_ts(str(due)) < at:
            rows.append(
                {
                    "asset_tag": appliance["asset_tag"],
                    "description": appliance["description"],
                    "location": appliance["location"],
                    "risk_band": appliance["risk_band"],
                    "next_due_at": due,
                    "days_overdue": (at - parse_ts(str(due))).days,
                }
            )
    rows.sort(key=lambda row: -int(row["days_overdue"]))
    return rows


def complete_repair(store: Store, repair_id: int, repaired_at: str, cost_cents: int) -> Record:
    """Complete a repair; release still needs a passing retest."""
    parse_ts(repaired_at, "repaired_at")
    with store.transaction():
        entry = store.transition(
            "pat_repairs",
            repair_id,
            "done",
            {"repaired_at": repaired_at, "cost_cents": cost_cents},
        )
        appliance = store.get("pat_appliances", int(entry["appliance_id"]))
    entry["asset_tag"] = appliance["asset_tag"]
    entry["appliance_status"] = appliance["status"]
    entry["release_needs_retest"] = appliance["status"] == "quarantined"
    return entry


def pat_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Test outcomes, quarantine, and repair spend over a window."""
    tests = store.list_between(
        "pat_tests",
        "tested_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    repairs = store.list_between("pat_repairs", "opened_at", format_ts(start), format_ts(end))
    appliances = store.list("pat_appliances")
    passes = commands.count_where(tests, "verdict", "pass")
    return {
        "appliances": len(appliances),
        "by_status": commands.counts_by(
            appliances, "status", ("in_service", "quarantined", "retired")
        ),
        "in_service": commands.count_where(appliances, "status", "in_service"),
        "quarantined": commands.count_where(appliances, "status", "quarantined"),
        "tests": len(tests),
        "passes": passes,
        "fails": commands.count_where(tests, "verdict", "fail"),
        "pass_rate_pct": passes * 100 // len(tests) if tests else 0,
        "by_risk_band": commands.counts_by(appliances, "risk_band", RISK_BANDS),
        "repairs": len(repairs),
        "repairs_open": commands.count_where(repairs, "status", "open"),
        "repair_cost_cents": commands.sum_where(repairs, "cost_cents", "status", "done"),
    }
