"""Service layer for staff: specs, pure rules, and domain logic.

Split from ``staff`` so the declarative and transactional
half reads separately from the CLI wiring; ``staff``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import (
    format_ts,
    minutes_between,
    overlaps,
    parse_ts,
    record_window,
    require_order,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.staff_timeoff import (
    AREAS,
)
from rinkline.store import Field, Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

ROLE_TITLES = (
    "ice_technician",
    "skate_guard",
    "cashier",
    "coach_assistant",
    "duty_manager",
    "cleaner",
)
MIN_SHIFT_MINUTES = 60.0
MAX_SHIFT_MINUTES = 720.0
REVIEW_INTERVAL_DAYS = 180
WARNING_LEVELS = ("verbal", "written", "final")
WARNING_EXPIRY_DAYS = {"verbal": 90, "written": 180, "final": 365}
WARNING_RANK = {level: rank for rank, level in enumerate(WARNING_LEVELS)}


def shift_minutes(shift: Record) -> float:
    starts = parse_ts(str(shift["starts_at"]))
    ends = parse_ts(str(shift["ends_at"]))
    return minutes_between(starts, ends)


def week_bounds(moment: datetime) -> tuple[datetime, datetime]:
    """Monday 00:00 UTC to the next Monday, containing ``moment``."""
    monday = (moment - timedelta(days=moment.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return monday, monday + timedelta(days=7)


def warning_expiry(level: str, warned_at: str) -> str:
    """Computed warning expiry by level, exact days out."""
    try:
        days = WARNING_EXPIRY_DAYS[level]
    except KeyError:
        raise ValidationError(f"unknown warning level {level!r}") from None
    return format_ts(parse_ts(warned_at, "warned_at") + timedelta(days=days))


def _validate_member(_store: Store, values: Record) -> None:
    if int(values["hourly_wage_cents"]) < 1:
        raise ValidationError("hourly_wage_cents must be at least 1")


def _scheduled_minutes(store: Store, staff_id: int, starts: datetime) -> float:
    """Scheduled minutes in the week containing ``starts``.

    The window is pushed into SQL as bound parameters
    (``list_between`` on ``starts_at``), so the cost is the week's
    shifts, not the member's whole history. Cancelled and no-show
    rows inside the window free their allowance.
    """
    week_start, week_end = week_bounds(starts)
    rows = store.between(
        "staff_shifts",
        "starts_at",
        week_start,
        week_end,
        where={"staff_id": staff_id},
    )
    return sum(
        shift_minutes(shift) for shift in rows if shift["status"] not in ("cancelled", "no_show")
    )


def _validate_shift(store: Store, values: Record) -> None:
    member = store.get("staff_members", int(values["staff_id"]))
    if member["status"] != "active":
        raise ConflictError(f"staff member {member['name']!r} is {member['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "shift")
    minutes = minutes_between(starts, ends)
    if not MIN_SHIFT_MINUTES <= minutes <= MAX_SHIFT_MINUTES:
        raise ValidationError(f"shift must run {MIN_SHIFT_MINUTES:g}-{MAX_SHIFT_MINUTES:g} minutes")
    own_id = values.get("id")
    # A clashing shift starts no earlier than one maximum shift
    # before this one ends; bound the scan to that window in SQL.
    candidates = store.list_between(
        "staff_shifts",
        "starts_at",
        format_ts(starts - timedelta(minutes=MAX_SHIFT_MINUTES)),
        format_ts(ends),
        where={"staff_id": values["staff_id"]},
    )
    for other in candidates:
        if other["id"] == own_id or other["status"] in ("cancelled", "no_show"):
            continue
        other_start, other_end = record_window(other)
        if overlaps(starts, ends, other_start, other_end):
            raise ConflictError(f"staff member already works shift #{other['id']} then")
    if values.get("status", "scheduled") not in ("cancelled", "no_show"):
        already = _scheduled_minutes(store, int(values["staff_id"]), starts)
        if own_id is not None:
            existing = store.get("staff_shifts", int(own_id))
            if int(existing["staff_id"]) == int(values["staff_id"]):
                already -= shift_minutes(existing)  # the row counted itself
        cap = int(member["max_weekly_minutes"])
        if already + minutes > cap:
            raise ValidationError(
                f"weekly cap is {cap} minutes; {already:g} already scheduled that week"
            )


def _validate_appraisal(store: Store, values: Record) -> None:
    member = store.get("staff_members", int(values["staff_id"]))
    if creating(values):
        if parse_ts(str(values["appraised_at"])) < parse_ts(str(member["hired_at"])):
            raise ValidationError("appraisal predates the member's hiring")
        if not values.get("next_review_at"):
            values["next_review_at"] = format_ts(
                parse_ts(str(values["appraised_at"])) + timedelta(days=REVIEW_INTERVAL_DAYS)
            )
        if len(str(values["strengths"]).strip()) < 10:
            raise ValidationError("strengths needs at least 10 characters")
        if len(str(values["development"]).strip()) < 10:
            raise ValidationError("development needs at least 10 characters")


def _validate_warning(store: Store, values: Record) -> None:
    member = store.get("staff_members", int(values["staff_id"]))
    if creating(values):
        if len(str(values["reason"]).strip()) < 10:
            raise ValidationError("warning reason needs at least 10 characters")
        if not values.get("expires_at"):
            values["expires_at"] = warning_expiry(str(values["level"]), str(values["warned_at"]))
        warned = parse_ts(str(values["warned_at"]))
        for other in store.list("staff_warnings", where={"staff_id": member["id"]}):
            if other["status"] != "active":
                continue
            if parse_ts(str(other["expires_at"])) <= warned:
                continue  # expired warnings stop counting
            if WARNING_RANK[str(other["level"])] >= WARNING_RANK[str(values["level"])]:
                raise ConflictError(
                    f"{member['name']!r} already holds a live {other['level']} warning "
                    f"until {other['expires_at']}"
                )


MEMBER_SPEC = spec(
    "staff_members",
    name=text(),
    role_title=text(choices=ROLE_TITLES),
    hourly_wage_cents=money(maximum=20_000),
    max_weekly_minutes=count(minimum=60, maximum=3_600, default=2_400),
    status=status("active", ("active", "on_leave", "inactive")),
    hired_at=stamp(),
    contact_email=email(required=False),
    unique=("name",),
    transitions={"active": ("on_leave", "inactive"), "on_leave": ("active", "inactive")},
    validate=_validate_member,
)

SHIFT_SPEC = spec(
    "staff_shifts",
    # Not ref(): a swap reassigns the shift, validation re-runs.
    staff_id=Field("staff_id", "int", minimum=1),
    starts_at=stamp(),
    ends_at=stamp(),
    area=text(choices=AREAS),
    status=status("scheduled", ("scheduled", "in_progress", "completed", "cancelled", "no_show")),
    clocked_in_at=stamp(required=False),
    clocked_out_at=stamp(required=False),
    break_minutes=count(maximum=120, default=0),
    notes=text(max_length=300, required=False, default=""),
    transitions={
        "scheduled": ("in_progress", "cancelled", "no_show"),
        "in_progress": ("completed",),
    },
    validate=_validate_shift,
)

APPRAISAL_SPEC = spec(
    "staff_appraisals",
    staff_id=ref(),
    appraised_at=stamp(),
    appraiser_name=text(),
    rating=count(minimum=1, maximum=5),
    strengths=text(max_length=500),
    development=text(max_length=500),
    next_review_at=stamp(required=False),
    status=status("recorded", ("recorded", "acknowledged", "disputed")),
    transitions={"recorded": ("acknowledged", "disputed")},
    validate=_validate_appraisal,
)

WARNING_SPEC = spec(
    "staff_warnings",
    staff_id=ref(),
    warned_at=stamp(),
    level=text(choices=WARNING_LEVELS),
    reason=text(max_length=500),
    issued_by=text(),
    expires_at=stamp(required=False),
    status=status("active", ("active", "expired", "overturned")),
    transitions={"active": ("expired", "overturned")},
    validate=_validate_warning,
)

SPECS = {s.table: s for s in (MEMBER_SPEC, SHIFT_SPEC, APPRAISAL_SPEC, WARNING_SPEC)}


# -- service layer ---------------------------------------------------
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
