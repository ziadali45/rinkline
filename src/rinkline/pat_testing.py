"""Portable appliance testing: pass limits are numbers, not opinions.

Rules unique to this slice:
- Class I appliances pass earth continuity at or under 100
  milliohms plus the lead allowance, and insulation at or over
  1 megohm; class II has no earth test and insulation at or over
  2 megohms. The verdict is computed from the readings, never
  typed by the tester, and a stored verdict that disagrees with
  the readings is refused in the creating transaction.
- A failed appliance is quarantined in the same transaction as
  the test that failed it. It cannot return to service until a
  later test passes every limit for its class; a repair record
  alone never releases it, because repaired is a claim and a
  passing retest is evidence.
- Repairs are recorded with fault, exact cost in cents, and
  completion date. A repair can only be opened for a
  quarantined appliance, so the register cannot accumulate
  repair bills for kit that was never failed.
- Retest intervals follow the appliance risk band: high-risk
  kitchen and workshop kit every 6 months, standard office kit
  every 24. Due dates are computed from the explicit test date.
- Overdue appliances are listed against an explicit date; the
  register never quietly extends an interval, and quarantined
  kit is reported separately from overdue in-service kit.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Appliance names and intervals are viewer-safe. Testing needs
  an operator; the register, repairs, and summary need a
  manager, because repair spend is commercial information.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.pat_testing_services import (
    APPLIANCE_SPEC,
    CLASSES,
    EARTH_LIMIT_MILLIOHMS,
    INSULATION_LIMIT_MEGOHMS,
    LEAD_ALLOWANCE_PER_METRE,
    REPAIR_SPEC,
    RETEST_MONTHS,
    RISK_BANDS,
    SPECS,
    TEST_SPEC,
    complete_repair,
    earth_limit_milliohms,
    failure_reasons,
    overdue_appliances,
    pat_summary,
    retest_due,
    test_appliance,
    verdict,
)
from rinkline.store import Record

__all__ = (
    "APPLIANCE_SPEC",
    "CLASSES",
    "COMMANDS",
    "EARTH_LIMIT_MILLIOHMS",
    "INSULATION_LIMIT_MEGOHMS",
    "LEAD_ALLOWANCE_PER_METRE",
    "REPAIR_SPEC",
    "RETEST_MONTHS",
    "RISK_BANDS",
    "SPECS",
    "TEST_SPEC",
    "add_appliance",
    "add_repair",
    "catalogue",
    "complete_repair",
    "earth_limit_milliohms",
    "failure_reasons",
    "list_appliances",
    "list_repairs",
    "overdue",
    "overdue_appliances",
    "pat_summary",
    "repair_complete",
    "retest_due",
    "retire",
    "summary",
    "test",
    "test_appliance",
    "verdict",
)

# -- CLI layer -------------------------------------------------------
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
add_repair = commands.creator("pat_repairs", ("appliance_id", "opened_at", "fault"))
list_repairs = commands.lister(
    "pat_repairs", order="opened_at", filters=("status",), int_filters=("appliance_id",)
)
retire = commands.dated_transitioner("pat_appliances", "retired")


@commands.options(
    "appliance_id", "tested_at", "earth_milliohms", "insulation_megohms", "lead_length_m"
)
def test(ctx: commands.Context, args: commands.Args) -> Record:
    """Test an appliance; verdict computed, failure quarantines it."""
    commands.require_date(args, "tested_at")
    return test_appliance(
        ctx.store,
        commands.require_int(args, "appliance_id"),
        args["tested_at"],
        commands.optional_int(args, "earth_milliohms", 0),
        commands.require_int(args, "insulation_megohms"),
        commands.optional_int(args, "lead_length_m", 0),
        ctx.actor.name,
    )


@commands.options("id", "repaired_at", "cost_cents")
def repair_complete(ctx: commands.Context, args: commands.Args) -> Record:
    """Complete a repair; retest still releases (manager)."""
    commands.require_date(args, "repaired_at")
    return complete_repair(
        ctx.store,
        commands.require_int(args, "id"),
        args["repaired_at"],
        commands.optional_int(args, "cost_cents", 0),
    )


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """In-service appliances past their retest date, explicit date."""
    return overdue_appliances(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Test outcomes and quarantine count over a window (manager)."""
    start, end = commands.date_window(args)
    return pat_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "pat",
    ("catalogue", "Classes, limits, intervals.", catalogue),
    ("overdue", "Appliances past retest date.", overdue),
    ("appliance-add", "Register an appliance (manager).", add_appliance),
    ("appliances", "Appliance register (manager).", list_appliances),
    ("test", "Test an appliance.", test),
    ("repair-add", "Open a repair (manager).", add_repair),
    ("repairs", "List repairs (manager).", list_repairs),
    ("repair-complete", "Complete a repair (manager).", repair_complete),
    ("retire", "Retire an appliance (manager).", retire),
    ("summary", "Testing summary (manager).", summary),
)
