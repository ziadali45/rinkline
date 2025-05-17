"""Accessibility: audits, defects, and the adjustments owed.

Rules unique to this slice:
- An audit scores each feature pass, partial, or fail against the
  standard named on the audit. The building score is computed:
  pass counts whole, partial counts half, in basis points, so a
  re-audit after fixes shows exact movement. A feature scored
  twice in one audit is refused, because double counting is how
  a score quietly improves without a single fix.
- A failed feature opens a defect with a severity and a remedy
  deadline computed from severity: critical (no step-free route)
  14 days, major 60, minor 180. Overdue defects are listed
  against an explicit date.
- Hearing loop, accessible toilet, and lift checks are weekly
  duties recorded like any other: a failed check opens a defect
  in the same transaction, so the loop is never silently dead.
  The weekly duty list names features with no check inside the
  interval at an explicit date.
- A defect cannot close without the fix recorded and a passing
  retest; closing on intention alone is refused.
- Adjustment requests are what individual visitors ask for:
  category, detail, and the date needed by. No name and no
  medical detail is stored, by design; the register holds what
  the building must provide, not who asked or why. A request
  fulfilled after its needed-by date is recorded late.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- The audit catalogue is viewer-safe. Checks and logging an
  adjustment request need an operator; audits, defects, the
  adjustment register, closure, and summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.accessibility_services import (
    ADJUSTMENT_CATEGORIES,
    ADJUSTMENT_SPEC,
    AUDIT_SPEC,
    CHECK_SPEC,
    CRITICAL_FEATURES,
    DEFECT_SPEC,
    FEATURES,
    REMEDY_DAYS,
    RESULT_SPEC,
    RESULTS,
    SEVERITIES,
    SPECS,
    WEEKLY_CHECKS,
    WEEKLY_INTERVAL_DAYS,
    accessibility_summary,
    audit_score_bps,
    fulfil_adjustment,
    overdue_defects,
    record_audit,
    record_check,
    remedy_deadline,
    severity_for,
    weekly_due,
)
from rinkline.errors import ConflictError
from rinkline.store import Record

__all__ = (
    "ADJUSTMENT_CATEGORIES",
    "ADJUSTMENT_SPEC",
    "AUDIT_SPEC",
    "CHECK_SPEC",
    "COMMANDS",
    "CRITICAL_FEATURES",
    "DEFECT_SPEC",
    "FEATURES",
    "REMEDY_DAYS",
    "RESULTS",
    "RESULT_SPEC",
    "SEVERITIES",
    "SPECS",
    "WEEKLY_CHECKS",
    "WEEKLY_INTERVAL_DAYS",
    "accessibility_summary",
    "audit_score_bps",
    "fulfil_adjustment",
    "overdue_defects",
    "record_audit",
    "record_check",
    "remedy_deadline",
    "severity_for",
    "weekly_due",
)


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    features=FEATURES,
    results=RESULTS,
    severities=SEVERITIES,
    remedy_days=dict(REMEDY_DAYS),
    weekly_checks=WEEKLY_CHECKS,
    adjustment_categories=ADJUSTMENT_CATEGORIES,
)
list_defects = commands.lister(
    "access_defects", order="deadline_at", filters=("status", "severity")
)
add_adjustment = commands.creator(
    "access_adjustments", ("requested_at", "category", "detail", "needed_by")
)
list_adjustments = commands.lister(
    "access_adjustments", order="needed_by", filters=("status", "category")
)


@commands.options("audited_at", "report_at", "auditor", "standard", "results")
def audit(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an audit from feature=result pairs; score computed."""
    commands.require_date(args, "audited_at")
    commands.require_date(args, "report_at")
    pairs: list[tuple[str, str]] = []
    for chunk in commands.require(args, "results").split(","):
        feature, _, result = chunk.partition(":")
        pairs.append((feature.strip(), result.strip()))
    return record_audit(
        ctx.store,
        args["audited_at"],
        args["report_at"],
        commands.require(args, "auditor"),
        commands.require(args, "standard"),
        pairs,
    )


@commands.options("feature", "checked_at", "result")
def check(ctx: commands.Context, args: commands.Args) -> Record:
    """Weekly duty check; a faulty feature opens a defect at once."""
    commands.require_date(args, "checked_at")
    return record_check(
        ctx.store,
        commands.require(args, "feature"),
        args["checked_at"],
        commands.require(args, "result"),
        ctx.actor.name,
    )


@commands.options("id", "fix", "retest", "at")
def close_defect(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a defect only with a fix and a passing retest."""
    commands.require_date(args, "at")
    retest = commands.require(args, "retest")
    if retest != "pass":
        raise ConflictError("a defect closes only on a passing retest")
    return ctx.store.transition(
        "access_defects",
        commands.require_int(args, "id"),
        "closed",
        {"fix": commands.require(args, "fix"), "retest": retest},
    )


@commands.options("id", "fulfilled_at")
def fulfil(ctx: commands.Context, args: commands.Args) -> Record:
    """Fulfil an adjustment request (manager)."""
    commands.require_date(args, "fulfilled_at")
    return fulfil_adjustment(ctx.store, commands.require_int(args, "id"), args["fulfilled_at"])


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open defects past their remedy deadline, explicit date."""
    return overdue_defects(ctx.store, commands.require_date(args, "at"))


@commands.options("at")
def checks_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Weekly checks due at an explicit date (manager)."""
    return weekly_due(ctx.store, commands.require_date(args, "at"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Latest score, open defects by severity (manager)."""
    start, end = commands.date_window(args)
    return accessibility_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "accessibility",
    ("catalogue", "Features and remedy clocks.", catalogue),
    ("audit", "Record an audit (manager).", audit),
    ("check", "Weekly duty check.", check),
    ("checks-due", "Weekly checks due (manager).", checks_due),
    ("defects", "Defect register (manager).", list_defects),
    ("overdue", "Defects past deadline (manager).", overdue),
    ("close", "Close a defect (manager).", close_defect),
    ("adjustment-add", "Log an adjustment request.", add_adjustment),
    ("adjustments", "Adjustment register (manager).", list_adjustments),
    ("adjustment-fulfil", "Fulfil an adjustment (manager).", fulfil),
    ("summary", "Accessibility summary (manager).", summary),
)
