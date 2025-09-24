"""Service layer for staff: transactional domain logic.

Constants, pure rules, validators, and specs live in
``staff_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import (
    parse_ts,
)
from rinkline.errors import ValidationError
from rinkline.staff_domain import APPRAISAL_SPEC as APPRAISAL_SPEC
from rinkline.staff_domain import MAX_SHIFT_MINUTES as MAX_SHIFT_MINUTES
from rinkline.staff_domain import MEMBER_SPEC as MEMBER_SPEC
from rinkline.staff_domain import MIN_SHIFT_MINUTES as MIN_SHIFT_MINUTES
from rinkline.staff_domain import REVIEW_INTERVAL_DAYS as REVIEW_INTERVAL_DAYS
from rinkline.staff_domain import ROLE_TITLES as ROLE_TITLES
from rinkline.staff_domain import SHIFT_SPEC as SHIFT_SPEC
from rinkline.staff_domain import SPECS as SPECS
from rinkline.staff_domain import WARNING_EXPIRY_DAYS as WARNING_EXPIRY_DAYS
from rinkline.staff_domain import WARNING_LEVELS as WARNING_LEVELS
from rinkline.staff_domain import WARNING_RANK as WARNING_RANK
from rinkline.staff_domain import WARNING_SPEC as WARNING_SPEC
from rinkline.staff_domain import shift_minutes as shift_minutes
from rinkline.staff_domain import warning_expiry as warning_expiry
from rinkline.staff_domain import week_bounds as week_bounds
from rinkline.store import Record, Store


def record_appraisal(
    store: Store,
    staff_id: int,
    appraised_at: str,
    appraiser_name: str,
    rating: int,
    strengths: str,
    development: str,
) -> Record:
    """Record an appraisal; next review computed 180 days out."""
    parse_ts(appraised_at, "appraised_at")
    return store.create(
        "staff_appraisals",
        {
            "staff_id": staff_id,
            "appraised_at": appraised_at,
            "appraiser_name": appraiser_name,
            "rating": rating,
            "strengths": strengths,
            "development": development,
        },
    )


def issue_warning(
    store: Store, staff_id: int, warned_at: str, level: str, reason: str, issued_by: str
) -> Record:
    """Issue a warning; expiry computed from its level."""
    parse_ts(warned_at, "warned_at")
    return store.create(
        "staff_warnings",
        {
            "staff_id": staff_id,
            "warned_at": warned_at,
            "level": level,
            "reason": reason,
            "issued_by": issued_by,
        },
    )


def reviews_due(store: Store, at: datetime, within_days: int = 30) -> list[Record]:
    """Staff whose next appraisal review falls inside a horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError(f"within_days must be 0-365: {within_days}")
    horizon = at + timedelta(days=within_days)
    latest: dict[int, Record] = {}
    for row in store.list("staff_appraisals", order="appraised_at"):
        latest[int(row["staff_id"])] = row
    rows: list[Record] = []
    for member in store.list("staff_members", where={"status": "active"}, order="name"):
        appraisal = latest.get(int(member["id"]))
        if appraisal is None:
            rows.append(
                {"staff_id": member["id"], "staff_name": member["name"], "next_review_at": None}
            )
            continue
        due = parse_ts(str(appraisal["next_review_at"]))
        if due <= horizon:
            rows.append(
                {
                    "staff_id": member["id"],
                    "staff_name": member["name"],
                    "next_review_at": appraisal["next_review_at"],
                    "days_until_due": (due - at).days,
                }
            )
    return rows


def staff_summary(store: Store, at: datetime) -> Record:
    """Roster, live warnings, and review pressure (manager)."""
    members = store.list("staff_members")
    warnings = [
        row
        for row in store.list("staff_warnings", where={"status": "active"})
        if parse_ts(str(row["expires_at"])) > at
    ]
    appraisals = store.list("staff_appraisals")
    return {
        "staff": len(members),
        "by_role": commands.counts_by(members, "role_title", ROLE_TITLES),
        "active": commands.count_where(members, "status", "active"),
        "live_warnings": len(warnings),
        "warnings_by_level": commands.counts_by(warnings, "level", WARNING_LEVELS),
        "appraisals": len(appraisals),
        "average_rating": (
            round(sum(int(row["rating"]) for row in appraisals) / len(appraisals), 2)
            if appraisals
            else None
        ),
        "reviews_due": len(reviews_due(store, at)),
    }
