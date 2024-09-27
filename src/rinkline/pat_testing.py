"""Portable appliance testing: pass limits are numbers, not opinions.

Rules unique to this slice:
- Class I appliances pass earth continuity at or under 100
  milliohms plus the lead allowance, and insulation at or over
  1 megohm; class II has no earth test and insulation at or over
  2 megohms. The verdict is computed from the readings, never
  typed by the tester.
- A failed appliance is quarantined in the same transaction as
  the test that failed it. It cannot return to service until a
  later test passes every limit for its class.
- Retest intervals follow the appliance risk band: high-risk
  kitchen and workshop kit every 6 months, standard office kit
  every 24. Due dates are computed from the explicit test date.
- Overdue appliances are listed against an explicit date; the
  register never quietly extends an interval.
- Appliance names and intervals are viewer-safe. Testing needs an
  operator; the register, quarantine release, and summary need a
  manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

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


APPLIANCE_SPEC = Spec(
    table="pat_appliances",
    fields=(
        text("asset_tag", max_length=30),
        text("description", max_length=80),
        text("location", max_length=60),
        text("appliance_class", choices=CLASSES),
        text("risk_band", choices=RISK_BANDS),
        stamp("next_due_at", required=False),
        status("in_service", ("in_service", "quarantined", "retired")),
    ),
    unique=("asset_tag",),
    transitions={
        "in_service": ("quarantined", "retired"),
        "quarantined": ("in_service", "retired"),
    },
    validate=_validate_appliance,
)

TEST_SPEC = Spec(
    table="pat_tests",
    fields=(
        ref("appliance_id"),
        stamp("tested_at"),
        text("tester", max_length=60),
        count("earth_milliohms", maximum=100_000, default=0),
        count("insulation_megohms", maximum=100_000),
        count("lead_length_m", maximum=100, default=0),
        text("verdict", choices=("pass", "fail")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_test,
)

SPECS = {s.table: s for s in (APPLIANCE_SPEC, TEST_SPEC)}

catalogue = commands.catalogue_of(
    classes=CLASSES,
    risk_bands=RISK_BANDS,
    retest_months=dict(RETEST_MONTHS),
    earth_limit_milliohms=EARTH_LIMIT_MILLIOHMS,
    insulation_limit_megohms=dict(INSULATION_LIMIT_MEGOHMS),
)
add_appliance = commands.creator(
    "pat_appliances", ("asset_tag", "description", "location", "appliance_class", "risk_band")
)
list_appliances = commands.lister(
    "pat_appliances", order="asset_tag", filters=("status", "risk_band")
)


@commands.options(
    "appliance_id", "tested_at", "earth_milliohms", "insulation_megohms", "lead_length_m"
)
def test(ctx: commands.Context, args: commands.Args) -> Record:
    """Test an appliance; verdict computed, failure quarantines it."""
    appliance = ctx.store.get("pat_appliances", commands.require_int(args, "appliance_id"))
    commands.require_date(args, "tested_at")
    earth = commands.optional_int(args, "earth_milliohms", 0)
    insulation = commands.require_int(args, "insulation_megohms")
    lead = commands.optional_int(args, "lead_length_m", 0)
    result = verdict(str(appliance["appliance_class"]), earth, insulation, lead)
    with ctx.store.transaction():
        entry = ctx.store.create(
            "pat_tests",
            {
                "appliance_id": appliance["id"],
                "tested_at": args["tested_at"],
                "tester": ctx.actor.name,
                "earth_milliohms": earth,
                "insulation_megohms": insulation,
                "lead_length_m": lead,
                "verdict": result,
            },
        )
        if result == "fail" and appliance["status"] == "in_service":
            ctx.store.transition("pat_appliances", int(appliance["id"]), "quarantined")
        if result == "pass":
            changes: Record = {
                "next_due_at": retest_due(args["tested_at"], str(appliance["risk_band"]))
            }
            if appliance["status"] == "quarantined":
                changes["status"] = "in_service"
            ctx.store.update("pat_appliances", int(appliance["id"]), changes)
    entry["asset_tag"] = appliance["asset_tag"]
    return entry


@commands.options("id", "at")
def retire(ctx: commands.Context, args: commands.Args) -> Record:
    """Retire an appliance for good (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition("pat_appliances", commands.require_int(args, "id"), "retired")


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """In-service appliances past their retest date, explicit date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for appliance in ctx.store.list("pat_appliances", where={"status": "in_service"}):
        due = appliance.get("next_due_at")
        if due and parse_ts(str(due)) < at:
            rows.append(
                {
                    "asset_tag": appliance["asset_tag"],
                    "description": appliance["description"],
                    "location": appliance["location"],
                    "next_due_at": due,
                    "days_overdue": (at - parse_ts(str(due))).days,
                }
            )
    rows.sort(key=lambda row: -int(row["days_overdue"]))
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Test outcomes and quarantine count over a window (manager)."""
    tests = commands.window_rows(ctx.store, "pat_tests", "tested_at", args, status="recorded")
    appliances = ctx.store.list("pat_appliances")
    return {
        "appliances": len(appliances),
        "in_service": commands.count_where(appliances, "status", "in_service"),
        "quarantined": commands.count_where(appliances, "status", "quarantined"),
        "tests": len(tests),
        "passes": commands.count_where(tests, "verdict", "pass"),
        "fails": commands.count_where(tests, "verdict", "fail"),
        "by_risk_band": {
            band: commands.count_where(appliances, "risk_band", band) for band in RISK_BANDS
        },
    }


COMMANDS = (
    commands.cmd("pat catalogue", "Classes, limits, intervals.", catalogue),
    commands.cmd("pat overdue", "Appliances past retest date.", overdue),
    commands.cmd("pat appliance-add", "Register an appliance (manager).", add_appliance),
    commands.cmd("pat appliances", "Appliance register (manager).", list_appliances),
    commands.cmd("pat test", "Test an appliance.", test),
    commands.cmd("pat retire", "Retire an appliance (manager).", retire),
    commands.cmd("pat summary", "Testing summary (manager).", summary),
)
