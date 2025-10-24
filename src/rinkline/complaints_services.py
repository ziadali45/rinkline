"""Service layer for complaints: transactional logic.

Constants, pure rules, validators, and specs live in
``complaints_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.complaints_domain import CATEGORIES, SEVERITIES, _complaint
from rinkline.dates import parse_ts
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def acknowledge(store: Store, complaint_id: int, acknowledged_at: str) -> Record:
    """Acknowledge a complaint; lateness against the clock is shown."""
    moment = parse_ts(acknowledged_at, "acknowledged_at")
    complaint = _complaint(store, complaint_id)
    updated = store.transition(
        "complaints",
        complaint_id,
        "acknowledged",
        {"acknowledged_at": acknowledged_at},
    )
    updated["ack_late"] = moment > parse_ts(str(complaint["ack_due_at"]))
    return updated


def investigate(
    store: Store,
    complaint_id: int,
    investigator_name: str,
    line_manager_name: str,
    started_at: str,
) -> Record:
    """Open an investigation and move the complaint, atomically."""
    parse_ts(started_at, "started_at")
    with store.transaction():
        row = store.create(
            "complaint_investigations",
            {
                "complaint_id": complaint_id,
                "investigator_name": investigator_name,
                "line_manager_name": line_manager_name,
                "started_at": started_at,
            },
        )
        store.transition("complaints", complaint_id, "investigating")
    return row


def resolve(
    store: Store,
    complaint_id: int,
    resolved_at: str,
    outcome: str,
    compensation_cents: int,
    complainant_told_at: str,
    resolved_by: str,
) -> Record:
    """Record the resolution and close the complaint together."""
    parse_ts(resolved_at, "resolved_at")
    parse_ts(complainant_told_at, "complainant_told_at")
    with store.transaction():
        row = store.create(
            "complaint_resolutions",
            {
                "complaint_id": complaint_id,
                "resolved_at": resolved_at,
                "outcome": outcome,
                "compensation_cents": compensation_cents,
                "complainant_told_at": complainant_told_at,
                "resolved_by": resolved_by,
            },
        )
        store.transition("complaints", complaint_id, "closed")
    complaint = _complaint(store, complaint_id)
    row["response_late"] = parse_ts(resolved_at) > parse_ts(str(complaint["response_due_at"]))
    return row


def overdue_complaints(store: Store, at: datetime) -> list[Record]:
    """Open complaints past their response deadline at a date."""
    rows = []
    for row in store.list("complaints", order="response_due_at"):
        if row["status"] in ("closed", "withdrawn"):
            continue
        if parse_ts(str(row["response_due_at"])) < at:
            row = dict(row)
            row["hours_overdue"] = int(
                (at - parse_ts(str(row["response_due_at"]))).total_seconds() // 3600
            )
            rows.append(row)
    return rows


def complaints_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Complaint volume, outcomes, and compensation (manager)."""
    received = store.between("complaints", "received_at", start, end)
    resolutions = store.between(
        "complaint_resolutions",
        "resolved_at",
        start,
        end,
        where={"status": "recorded"},
    )
    return {
        "received": len(received),
        "by_severity": commands.counts_by(received, "severity", SEVERITIES),
        "by_category": commands.counts_by(received, "category", CATEGORIES),
        "closed": commands.count_where(received, "status", "closed"),
        "upheld": commands.count_where(resolutions, "outcome", "upheld"),
        "compensation_cents": commands.total_cents(resolutions, "compensation_cents"),
    }
