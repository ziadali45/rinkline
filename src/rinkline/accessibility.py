"""Accessibility: audits, defects, and the adjustments owed.

Rules unique to this slice:
- An audit scores each feature pass, partial, or fail against the
  standard named on the audit. The building score is computed:
  pass counts whole, partial counts half, in basis points, so a
  re-audit after fixes shows exact movement.
- A failed feature opens a defect with a severity and a remedy
  deadline computed from severity: critical (no step-free route)
  14 days, major 60, minor 180. Overdue defects are listed
  against an explicit date.
- Hearing loop, accessible toilet, and lift checks are weekly
  duties recorded like any other: a failed check opens a defect
  in the same transaction, so the loop is never silently dead.
- A defect cannot close without the fix recorded and a retest
  result; closing on intention alone is refused.
- The audit catalogue is viewer-safe. Checks need an operator;
  audits, defects, closure, and the summary need a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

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


def _validate_audit(_store: Store, values: Record) -> None:
    if parse_ts(str(values["audited_at"])) > parse_ts(str(values["report_at"])):
        raise ValidationError("audit report_at is before audited_at")


def _validate_defect(store: Store, values: Record) -> None:
    store.get("access_audits", int(values["audit_id"])) if values.get("audit_id") else None


AUDIT_SPEC = Spec(
    table="access_audits",
    fields=(
        stamp("audited_at"),
        stamp("report_at"),
        text("auditor", max_length=60),
        text("standard", max_length=60),
        count("score_bps", maximum=10_000, default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_audit,
)

RESULT_SPEC = Spec(
    table="access_results",
    fields=(
        ref("audit_id"),
        text("feature", choices=FEATURES),
        text("result", choices=RESULTS),
        text("notes", max_length=200, required=False, default=""),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

DEFECT_SPEC = Spec(
    table="access_defects",
    fields=(
        ref("audit_id", required=False),
        text("feature", choices=FEATURES),
        text("severity", choices=SEVERITIES),
        stamp("opened_at"),
        stamp("deadline_at"),
        text("fix", max_length=200, required=False, default=""),
        text("retest", choices=RESULTS, required=False, default=None),
        status("open", ("open", "fixed", "closed")),
    ),
    transitions={"open": ("fixed", "closed"), "fixed": ("closed", "open")},
    validate=_validate_defect,
)

CHECK_SPEC = Spec(
    table="access_checks",
    fields=(
        text("feature", choices=WEEKLY_CHECKS),
        stamp("checked_at"),
        text("checked_by", max_length=60),
        text("result", choices=("working", "faulty")),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (AUDIT_SPEC, RESULT_SPEC, DEFECT_SPEC, CHECK_SPEC)}

catalogue = commands.catalogue_of(
    features=FEATURES,
    results=RESULTS,
    severities=SEVERITIES,
    remedy_days=dict(REMEDY_DAYS),
    weekly_checks=WEEKLY_CHECKS,
)
list_defects = commands.lister(
    "access_defects", order="deadline_at", filters=("status", "severity")
)


@commands.options("audited_at", "report_at", "auditor", "standard", "results")
def audit(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an audit from feature=result pairs; score computed.

    ``--results`` is comma-separated ``feature:result`` pairs.
    Failed features open defects with severity by feature criticality.
    """
    commands.require_date(args, "audited_at")
    commands.require_date(args, "report_at")
    pairs: list[tuple[str, str]] = []
    for chunk in commands.require(args, "results").split(","):
        feature, _, result = chunk.partition(":")
        feature, result = feature.strip(), result.strip()
        if feature not in FEATURES or result not in RESULTS:
            raise ValidationError(f"bad feature result {chunk!r}")
        pairs.append((feature, result))
    if len({feature for feature, _ in pairs}) != len(pairs):
        raise ValidationError("a feature cannot be scored twice in one audit")
    score = audit_score_bps([result for _feature, result in pairs])
    with ctx.store.transaction():
        entry = ctx.store.create(
            "access_audits",
            {
                "audited_at": args["audited_at"],
                "report_at": args["report_at"],
                "auditor": commands.require(args, "auditor"),
                "standard": commands.require(args, "standard"),
                "score_bps": score,
            },
        )
        defects = 0
        for feature, result in pairs:
            ctx.store.create(
                "access_results", {"audit_id": entry["id"], "feature": feature, "result": result}
            )
            if result == "fail":
                severity = "critical" if feature in ("step_free_entry", "lift") else "major"
                ctx.store.create(
                    "access_defects",
                    {
                        "audit_id": entry["id"],
                        "feature": feature,
                        "severity": severity,
                        "opened_at": args["report_at"],
                        "deadline_at": remedy_deadline(args["report_at"], severity),
                    },
                )
                defects += 1
    entry["defects_opened"] = defects
    return entry


@commands.options("feature", "checked_at", "result")
def check(ctx: commands.Context, args: commands.Args) -> Record:
    """Weekly duty check; a faulty feature opens a defect at once."""
    commands.require_date(args, "checked_at")
    feature = commands.require(args, "feature")
    result = commands.require(args, "result")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "access_checks",
            {
                "feature": feature,
                "checked_at": args["checked_at"],
                "checked_by": ctx.actor.name,
                "result": result,
            },
        )
        entry["defect_opened"] = result == "faulty"
        if entry["defect_opened"]:
            defect = ctx.store.create(
                "access_defects",
                {
                    "feature": feature,
                    "severity": "major",
                    "opened_at": args["checked_at"],
                    "deadline_at": remedy_deadline(args["checked_at"], "major"),
                },
            )
            entry["defect_id"] = defect["id"]
    return entry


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


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open defects past their remedy deadline, explicit date."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for defect in ctx.store.list("access_defects", where={"status": "open"}, order="deadline_at"):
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


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Latest score, open defects by severity (manager)."""
    audits = commands.window_rows(ctx.store, "access_audits", "audited_at", args, status="recorded")
    defects = ctx.store.list("access_defects")
    checks = commands.window_rows(ctx.store, "access_checks", "checked_at", args, status="recorded")
    return {
        "audits": len(audits),
        "latest_score_bps": int(audits[-1]["score_bps"]) if audits else 0,
        "open_defects": commands.count_where(defects, "status", "open"),
        "critical_open": sum(
            1 for d in defects if d["status"] == "open" and d["severity"] == "critical"
        ),
        "closed_defects": commands.count_where(defects, "status", "closed"),
        "checks": len(checks),
        "faulty_checks": commands.count_where(checks, "result", "faulty"),
    }


COMMANDS = (
    commands.cmd("accessibility catalogue", "Features and remedy clocks.", catalogue),
    commands.cmd("accessibility audit", "Record an audit (manager).", audit),
    commands.cmd("accessibility check", "Weekly duty check.", check),
    commands.cmd("accessibility defects", "Defect register (manager).", list_defects),
    commands.cmd("accessibility overdue", "Defects past deadline (manager).", overdue),
    commands.cmd("accessibility close", "Close a defect (manager).", close_defect),
    commands.cmd("accessibility summary", "Accessibility summary (manager).", summary),
)
