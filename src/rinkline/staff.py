"""Staff: roster, shifts, appraisals, and warnings.

Rules unique to this slice:
- A shift runs 60-720 minutes. Shorter is a favour, not a shift;
  longer breaks working-time sense, so both are refused. One
  person cannot hold two overlapping shifts, and scheduled
  minutes in the Monday-Sunday week containing a new shift may
  not pass that person's ``max_weekly_minutes`` cap. Cancelled
  and no-show shifts free both the slot and the allowance. The
  weekly total is a bound-parameter window query over that week,
  never a load of the member's whole shift history.
- Pay is exact integer cents: paid minutes are clocked minutes
  less the unpaid break, the first 480 paid minutes pay the
  plain hourly wage, and minutes past that pay time-and-a-half.
- Appraisals are dated, rated 1-5, and carry strengths and a
  development point in words; the next review is computed 180
  days out so reviews cannot silently slip a year. An appraisal
  is acknowledged or disputed, never edited after the fact.
- Warnings escalate by level with computed expiry — verbal 90
  days, written 180, final 365 — and a live warning of the same
  or higher level blocks issuing a duplicate at that level, so
  the record shows progression, not repetition. Expired warnings
  stop counting; overturning is a manager act with the row kept.
- Wages, emails, appraisals, and warnings are sensitive: every
  read here needs a manager. Coverage counts carry no names, so
  a viewer may see whether each area is staffed on a day.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.staff_services import (
    APPRAISAL_SPEC,
    MAX_SHIFT_MINUTES,
    MEMBER_SPEC,
    MIN_SHIFT_MINUTES,
    REVIEW_INTERVAL_DAYS,
    ROLE_TITLES,
    SHIFT_SPEC,
    SPECS,
    WARNING_EXPIRY_DAYS,
    WARNING_LEVELS,
    WARNING_RANK,
    WARNING_SPEC,
    issue_warning,
    record_appraisal,
    reviews_due,
    shift_minutes,
    staff_summary,
    warning_expiry,
    week_bounds,
)
from rinkline.staff_timeoff import (
    AREAS,
    clock_in,
    clock_out,
    coverage,
    hours,
    paid_minutes,
    pay_cents,
    swap_shift,
)

__all__ = (
    "APPRAISAL_SPEC",
    "AREAS",
    "COMMANDS",
    "MAX_SHIFT_MINUTES",
    "MEMBER_SPEC",
    "MIN_SHIFT_MINUTES",
    "REVIEW_INTERVAL_DAYS",
    "ROLE_TITLES",
    "SHIFT_SPEC",
    "SPECS",
    "WARNING_EXPIRY_DAYS",
    "WARNING_LEVELS",
    "WARNING_RANK",
    "WARNING_SPEC",
    "clock_in",
    "clock_out",
    "coverage",
    "hours",
    "issue_warning",
    "paid_minutes",
    "pay_cents",
    "record_appraisal",
    "reviews_due",
    "shift_minutes",
    "staff_summary",
    "swap_shift",
    "warning_expiry",
    "week_bounds",
)


# -- CLI layer -------------------------------------------------------
add_member = commands.creator(
    "staff_members",
    ("name", "role_title", "hourly_wage_cents", "max_weekly_minutes", "hired_at", "contact_email"),
)
list_members = commands.lister("staff_members", order="name", filters=("role_title", "status"))
show_member = commands.shower("staff_members")
deactivate_member = commands.transitioner("staff_members", "inactive")
add_shift = commands.creator("staff_shifts", ("staff_id", "starts_at", "ends_at", "area", "notes"))
list_shifts = commands.lister(
    "staff_shifts", order="starts_at", filters=("area", "status"), int_filters=("staff_id",)
)
cancel_shift = commands.transitioner("staff_shifts", "cancelled")
no_show_shift = commands.transitioner("staff_shifts", "no_show")
list_appraisals = commands.lister(
    "staff_appraisals", order="appraised_at", filters=("status",), int_filters=("staff_id",)
)
list_warnings = commands.lister(
    "staff_warnings", order="warned_at", filters=("level", "status"), int_filters=("staff_id",)
)
acknowledge_appraisal = commands.transitioner("staff_appraisals", "acknowledged")
dispute_appraisal = commands.transitioner("staff_appraisals", "disputed")
overturn_warning = commands.transitioner("staff_warnings", "overturned")


appraisal_add = commands.delegate(
    record_appraisal,
    "staff_id:int",
    "appraised_at",
    "@actor",
    "rating:int",
    "strengths",
    "development",
)


warning_add = commands.delegate(
    issue_warning,
    "staff_id:int",
    "warned_at",
    "level",
    "reason",
    "@actor",
)


reviews_due_cmd = commands.delegate(reviews_due, "at:date", "within_days:int=30")


summary = commands.delegate(staff_summary, "at:date")


COMMANDS = commands.registry(
    "staff",
    ("add", "Register a staff member (wage sensitive).", add_member),
    ("list", "List staff with wages (manager).", list_members),
    ("show", "Show one staff member (manager).", show_member),
    ("deactivate", "Deactivate a staff member.", deactivate_member),
    ("appraisal-add", "Record an appraisal (manager).", appraisal_add),
    ("appraisals", "Staff appraisals (manager).", list_appraisals),
    ("appraisal-acknowledge", "Acknowledge an appraisal (manager).", acknowledge_appraisal),
    ("appraisal-dispute", "Dispute an appraisal (manager).", dispute_appraisal),
    ("warning-add", "Issue a warning (manager).", warning_add),
    ("warnings", "Staff warnings (manager).", list_warnings),
    ("warning-overturn", "Overturn a warning (manager).", overturn_warning),
    ("reviews-due", "Appraisal reviews due (manager).", reviews_due_cmd),
    ("summary", "Staff summary (manager).", summary),
) + commands.registry(
    "shifts",
    ("add", "Schedule a shift within the weekly cap.", add_shift),
    ("list", "List shifts by start.", list_shifts),
    ("cancel", "Cancel a scheduled shift.", cancel_shift),
    ("no-show", "Mark a scheduled shift as no-show.", no_show_shift),
)
