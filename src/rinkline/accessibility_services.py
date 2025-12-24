"""Service layer for accessibility: specs, pure rules, and domain logic.

Split from ``accessibility`` so the declarative and transactional
half reads separately from the CLI wiring; ``accessibility``
re-exports these names for existing callers.
Reports live in ``accessibility_reports``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.accessibility_reports import ADJUSTMENT_CATEGORIES as ADJUSTMENT_CATEGORIES
from rinkline.accessibility_reports import SEVERITIES as SEVERITIES
from rinkline.accessibility_reports import WEEKLY_CHECKS as WEEKLY_CHECKS
from rinkline.accessibility_reports import WEEKLY_INTERVAL_DAYS as WEEKLY_INTERVAL_DAYS
from rinkline.accessibility_reports import accessibility_summary as accessibility_summary
from rinkline.accessibility_reports import fulfil_adjustment as fulfil_adjustment
from rinkline.accessibility_reports import overdue_defects as overdue_defects
from rinkline.accessibility_reports import weekly_due as weekly_due
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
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
REMEDY_DAYS = {"critical": 14, "major": 60, "minor": 180}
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
