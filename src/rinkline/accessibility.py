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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

FEATURES = (
    "step_free_entry",
    "accessible_toilet",
    "hearing_loop",
    "lift",
    "changing_places",
    "visual_alarm",
    "tactile_signage",
    "accessible_parking",
    "viewing_platform",
    "quiet_room",
)
RESULTS = ("pass", "partial", "fail")
SEVERITIES = ("critical", "major", "minor")
REMEDY_DAYS = {"critical": 14, "major": 60, "minor": 180}
WEEKLY_CHECKS = ("hearing_loop", "accessible_toilet", "lift")
WEEKLY_INTERVAL_DAYS = 7
ADJUSTMENT_CATEGORIES = (
    "step_free",
    "hearing",
    "visual",
    "quiet_space",
    "seating",
    "assistance",
    "equipment",
    "other",
)
CRITICAL_FEATURES = ("step_free_entry", "lift")


def audit_score_bps(results: list[str]) -> int:
    """Building score in basis points: pass whole, partial half."""
    if not results:
        raise ValidationError("an audit needs at least one feature result")
    points = sum(2 if result == "pass" else 1 if result == "partial" else 0 for result in results)
    return points * 10_000 // (2 * len(results))


def remedy_deadline(opened_at: str, severity: str) -> str:
    """Defect remedy deadline from severity, explicit date."""
    if severity not in REMEDY_DAYS:
        raise ValidationError(f"unknown severity {severity!r}")
    return format_ts(parse_ts(opened_at, "opened_at") + timedelta(days=REMEDY_DAYS[severity]))


def severity_for(feature: str) -> str:
    """Defect severity for a failed feature, stated in one place."""
    return "critical" if feature in CRITICAL_FEATURES else "major"


def _validate_audit(_store: Store, values: Record) -> None:
    if parse_ts(str(values["audited_at"])) > parse_ts(str(values["report_at"])):
        raise ValidationError("audit report_at is before audited_at")


def _validate_defect(store: Store, values: Record) -> None:
    if values.get("audit_id"):
        store.get("access_audits", int(values["audit_id"]))
    expected = remedy_deadline(str(values["opened_at"]), str(values["severity"]))
    if str(values["deadline_at"]) != expected:
        raise ValidationError(f"deadline_at must be the computed {expected}")


def _validate_adjustment(_store: Store, values: Record) -> None:
    if parse_ts(str(values["needed_by"])) < parse_ts(str(values["requested_at"])):
        raise ValidationError("adjustment needed_by is before requested_at")
    if values.get("fulfilled_at") and parse_ts(str(values["fulfilled_at"])) < parse_ts(
        str(values["requested_at"])
    ):
        raise ValidationError("fulfilled_at cannot pass before requested_at")


AUDIT_SPEC = spec(
    "access_audits",
    audited_at=stamp(),
    report_at=stamp(),
    auditor=text(max_length=60),
    standard=text(max_length=60),
    score_bps=count(maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_audit,
)

RESULT_SPEC = spec(
    "access_results",
    audit_id=ref(),
    feature=text(choices=FEATURES),
    result=text(choices=RESULTS),
    notes=text(max_length=200, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DEFECT_SPEC = spec(
    "access_defects",
    audit_id=ref(required=False),
    feature=text(choices=FEATURES),
    severity=text(choices=SEVERITIES),
    opened_at=stamp(),
    deadline_at=stamp(),
    fix=text(max_length=200, required=False, default=""),
    retest=text(choices=RESULTS, required=False, default=None),
    status=status("open", ("open", "fixed", "closed")),
    transitions={"open": ("fixed", "closed"), "fixed": ("closed", "open")},
    validate=_validate_defect,
)

CHECK_SPEC = spec(
    "access_checks",
    feature=text(choices=WEEKLY_CHECKS),
    checked_at=stamp(),
    checked_by=text(max_length=60),
    result=text(choices=("working", "faulty")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

ADJUSTMENT_SPEC = spec(
    "access_adjustments",
    requested_at=stamp(),
    category=text(choices=ADJUSTMENT_CATEGORIES),
    detail=text(max_length=200),
    needed_by=stamp(),
    fulfilled_at=stamp(required=False),
    status=status("open", ("open", "fulfilled", "declined")),
    transitions={"open": ("fulfilled", "declined")},
    validate=_validate_adjustment,
)

SPECS = {s.table: s for s in (AUDIT_SPEC, RESULT_SPEC, DEFECT_SPEC, CHECK_SPEC, ADJUSTMENT_SPEC)}


# -- service layer ---------------------------------------------------
def record_audit(
    store: Store,
    audited_at: str,
    report_at: str,
    auditor: str,
    standard: str,
    pairs: list[tuple[str, str]],
) -> Record:
    """Record an audit from feature/result pairs; score computed."""
    parse_ts(audited_at, "audited_at")
    parse_ts(report_at, "report_at")
    for feature, result in pairs:
        if feature not in FEATURES or result not in RESULTS:
            raise ValidationError(f"bad feature result {feature}:{result}")
    if len({feature for feature, _ in pairs}) != len(pairs):
        raise ValidationError("a feature cannot be scored twice in one audit")
    score = audit_score_bps([result for _feature, result in pairs])
    with store.transaction():
        entry = store.create(
            "access_audits",
            {
                "audited_at": audited_at,
                "report_at": report_at,
                "auditor": auditor,
                "standard": standard,
                "score_bps": score,
            },
        )
        defects = 0
        for feature, result in pairs:
            store.create(
                "access_results",
                {"audit_id": entry["id"], "feature": feature, "result": result},
            )
            if result == "fail":
                severity = severity_for(feature)
                store.create(
                    "access_defects",
                    {
                        "audit_id": entry["id"],
                        "feature": feature,
                        "severity": severity,
                        "opened_at": report_at,
                        "deadline_at": remedy_deadline(report_at, severity),
                    },
                )
                defects += 1
    entry["defects_opened"] = defects
    return entry


def record_check(
    store: Store, feature: str, checked_at: str, result: str, checked_by: str
) -> Record:
    """Weekly duty check; a faulty feature opens a defect at once."""
    parse_ts(checked_at, "checked_at")
    with store.transaction():
        entry = store.create(
            "access_checks",
            {
                "feature": feature,
                "checked_at": checked_at,
                "checked_by": checked_by,
                "result": result,
            },
        )
        entry["defect_opened"] = result == "faulty"
        if entry["defect_opened"]:
            severity = severity_for(feature)
            defect = store.create(
                "access_defects",
                {
                    "feature": feature,
                    "severity": severity,
                    "opened_at": checked_at,
                    "deadline_at": remedy_deadline(checked_at, severity),
                },
            )
            entry["defect_id"] = defect["id"]
    return entry


def weekly_due(store: Store, at: datetime) -> list[Record]:
    """Weekly features with no check inside the interval at ``at``."""
    rows: list[Record] = []
    for feature in WEEKLY_CHECKS:
        last = store.latest(
            "access_checks",
            where={"feature": feature, "status": "recorded"},
            order="checked_at",
        )
        if last is None:
            rows.append({"feature": feature, "last_checked_at": None, "days_overdue": None})
            continue
        due = parse_ts(str(last["checked_at"])) + timedelta(days=WEEKLY_INTERVAL_DAYS)
        if due < at:
            rows.append(
                {
                    "feature": feature,
                    "last_checked_at": last["checked_at"],
                    "days_overdue": (at - due).days,
                }
            )
    return rows


def fulfil_adjustment(store: Store, adjustment_id: int, fulfilled_at: str) -> Record:
    """Fulfil an adjustment request; lateness is recorded exact."""
    fulfilled = parse_ts(fulfilled_at, "fulfilled_at")
    entry = store.transition(
        "access_adjustments", adjustment_id, "fulfilled", {"fulfilled_at": fulfilled_at}
    )
    entry["late"] = fulfilled > parse_ts(str(entry["needed_by"]))
    entry["days_late"] = max(0, (fulfilled - parse_ts(str(entry["needed_by"]))).days)
    return entry


def overdue_defects(store: Store, at: datetime) -> list[Record]:
    """Open defects past their remedy deadline at ``at``."""
    rows: list[Record] = []
    for defect in store.list("access_defects", where={"status": "open"}, order="deadline_at"):
        if parse_ts(str(defect["deadline_at"])) < at:
            rows.append(
                {
                    "id": defect["id"],
                    "feature": defect["feature"],
                    "severity": defect["severity"],
                    "deadline_at": defect["deadline_at"],
                    "days_overdue": (at - parse_ts(str(defect["deadline_at"]))).days,
                }
            )
    return rows


def accessibility_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Latest score, open defects, checks, and adjustments."""
    audits = store.list_between(
        "access_audits",
        "audited_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    checks = store.list_between(
        "access_checks",
        "checked_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    adjustments = store.list_between(
        "access_adjustments", "requested_at", format_ts(start), format_ts(end)
    )
    defects = store.list("access_defects")
    open_defects = [d for d in defects if d["status"] == "open"]
    return {
        "audits": len(audits),
        "latest_score_bps": int(audits[-1]["score_bps"]) if audits else 0,
        "open_defects": len(open_defects),
        "open_by_severity": commands.counts_by(open_defects, "severity", SEVERITIES),
        "critical_open": sum(1 for d in open_defects if d["severity"] == "critical"),
        "closed_defects": commands.count_where(defects, "status", "closed"),
        "checks": len(checks),
        "faulty_checks": commands.count_where(checks, "result", "faulty"),
        "adjustments": len(adjustments),
        "adjustments_open": commands.count_where(adjustments, "status", "open"),
        "adjustments_fulfilled": commands.count_where(adjustments, "status", "fulfilled"),
        "adjustments_by_category": commands.counts_by(
            adjustments, "category", ADJUSTMENT_CATEGORIES
        ),
    }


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
