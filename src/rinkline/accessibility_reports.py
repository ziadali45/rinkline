"""Reports for accessibility: due checks and overdue defects.

Weekly checks due, adjustment fulfilment, overdue defects,
and the window summary, with the cadence constants they
read, split from ``accessibility_services`` so oversight
reads stay apart from audits being recorded."""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.store import Record, Store

SEVERITIES = ("critical", "major", "minor")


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
    """Open defects past their remedy deadline at ``at``.

    The deadline comparison runs in SQL before any row leaves the
    database, so a long register of in-date defects costs one
    bounded range scan, not a whole-table load filtered here.
    """
    rows: list[Record] = []
    overdue = store.list_compared(
        "access_defects",
        "deadline_at",
        "<",
        format_ts(at),
        where={"status": "open"},
        order="deadline_at",
    )
    for defect in overdue:
        rows.append(
            {
                "id": defect["id"],
                "feature": defect["feature"],
                "severity": defect["severity"],
                "deadline_at": defect["deadline_at"],
                # Calendar days overdue: a deadline at 09:00 is ten
                # days overdue on the morning ten dates later, not
                # nine whole 24-hour spans.
                "days_overdue": (at.date() - parse_ts(str(defect["deadline_at"])).date()).days,
            }
        )
    return rows


def accessibility_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Latest score, open defects, checks, and adjustments.

    Every figure is a bound-parameter SQL aggregate: windowed
    counts and groupings for audits, checks, and adjustments, and
    standing counts for the defect register. No table is loaded
    to be filtered or tallied in Python, and the latest score is
    one ``ORDER BY ... LIMIT 1`` row inside the same window.
    """
    window = store.window(start, end)
    latest = store.conn.execute(
        "SELECT score_bps FROM access_audits"
        " WHERE status = ? AND audited_at >= ? AND audited_at < ?"
        " ORDER BY audited_at DESC, id DESC LIMIT 1",
        ("recorded", format_ts(start), format_ts(end)),
    ).fetchone()
    open_by_severity = store.group_counts(
        "access_defects", "severity", where={"status": "open"}, choices=SEVERITIES
    )
    adjustment_statuses = store.group_counts(
        "access_adjustments",
        "status",
        window=("requested_at", start, end),
        choices=("open", "fulfilled", "declined"),
    )
    return {
        "audits": window.count("access_audits", "audited_at", status="recorded"),
        "latest_score_bps": int(latest["score_bps"]) if latest is not None else 0,
        "open_defects": sum(open_by_severity.values()),
        "open_by_severity": open_by_severity,
        "critical_open": open_by_severity["critical"],
        "closed_defects": store.count("access_defects", {"status": "closed"}),
        "checks": window.count("access_checks", "checked_at", status="recorded"),
        "faulty_checks": window.count(
            "access_checks", "checked_at", status="recorded", result="faulty"
        ),
        "adjustments": sum(adjustment_statuses.values()),
        "adjustments_open": adjustment_statuses["open"],
        "adjustments_fulfilled": adjustment_statuses["fulfilled"],
        "adjustments_by_category": store.group_counts(
            "access_adjustments",
            "category",
            window=("requested_at", start, end),
            choices=ADJUSTMENT_CATEGORIES,
        ),
    }
