"""Staff roster and shifts: scheduling, clocking, and paid hours.

Rules unique to this slice:
- A shift runs 60-720 minutes. Shorter is a favour, not a shift;
  longer breaks working-time sense, so both are refused.
- One person cannot hold two overlapping shifts, and the scheduled
  minutes in the Monday-Sunday week containing a new shift may not
  pass that person's ``max_weekly_minutes`` cap. Cancelled and
  no-show shifts free both the slot and the weekly allowance.
- Pay is exact integer cents: paid minutes are clocked minutes less
  the unpaid break, the first 480 paid minutes of a shift pay the
  plain hourly wage, and minutes past that pay time-and-a-half.
  Rounding is half-up on the final cent, never float money stored.
- Clocking in more than 30 minutes before the shift, or after it
  ends, is refused; clocking out must follow clocking in and the
  break must fit inside the clocked span.
- Wages and contact emails are sensitive: roster reads and the
  hours/pay report need a manager. Coverage counts carry no names,
  so a viewer may see whether each area is staffed on a day.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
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
from rinkline.store import Field, Record, Spec, Store, count, money, stamp, status, text

__all__ = [
    "AREAS",
    "clock_in",
    "clock_out",
    "coverage",
    "hours",
    "paid_minutes",
    "pay_cents",
    "swap_shift",
]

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
EMAIL_PATTERN = r"[^@\s]+@[^@\s]+[.][^@\s]+"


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


def _validate_member(_store: Store, values: Record) -> None:
    if int(values["hourly_wage_cents"]) < 1:
        raise ValidationError("hourly_wage_cents must be at least 1")


MEMBER_SPEC = Spec(
    table="staff_members",
    fields=(
        text("name"),
        text("role_title", choices=ROLE_TITLES),
        money("hourly_wage_cents", maximum=20_000),
        count("max_weekly_minutes", minimum=60, maximum=3_600, default=2_400),
        status("active", ("active", "on_leave", "inactive")),
        stamp("hired_at"),
        text("contact_email", 120, required=False, pattern=EMAIL_PATTERN),
    ),
    unique=("name",),
    transitions={
        "active": ("on_leave", "inactive"),
        "on_leave": ("active", "inactive"),
    },
    validate=_validate_member,
)


def _scheduled_minutes(store: Store, staff_id: int, starts: datetime) -> float:
    week_start, week_end = week_bounds(starts)
    total = 0.0
    for shift in store.list("staff_shifts", where={"staff_id": staff_id}):
        if shift["status"] in ("cancelled", "no_show"):
            continue
        shift_start = parse_ts(str(shift["starts_at"]))
        if week_start <= shift_start < week_end:
            total += shift_minutes(shift)
    return total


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
    for other in store.list("staff_shifts", where={"staff_id": values["staff_id"]}):
        if other["id"] == own_id or other["status"] in ("cancelled", "no_show"):
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end and other_start < ends:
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


SHIFT_SPEC = Spec(
    table="staff_shifts",
    fields=(
        # Not ref(): a swap reassigns the shift, validation re-runs.
        Field("staff_id", "int", minimum=1),
        stamp("starts_at"),
        stamp("ends_at"),
        text("area", choices=AREAS),
        status(
            "scheduled",
            ("scheduled", "in_progress", "completed", "cancelled", "no_show"),
        ),
        stamp("clocked_in_at", required=False),
        stamp("clocked_out_at", required=False),
        count("break_minutes", maximum=120, default=0),
        text("notes", 300, required=False, default=""),
    ),
    transitions={
        "scheduled": ("in_progress", "cancelled", "no_show"),
        "in_progress": ("completed",),
    },
    validate=_validate_shift,
)

SPECS = {spec.table: spec for spec in (MEMBER_SPEC, SHIFT_SPEC)}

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


COMMANDS = (
    commands.cmd("staff add", "Register a staff member (wage sensitive).", add_member),
    commands.cmd("staff list", "List staff with wages (manager).", list_members),
    commands.cmd("staff show", "Show one staff member (manager).", show_member),
    commands.cmd("staff deactivate", "Deactivate a staff member.", deactivate_member),
    commands.cmd("shifts add", "Schedule a shift within the weekly cap.", add_shift),
    commands.cmd("shifts list", "List shifts by start.", list_shifts),
    commands.cmd("shifts cancel", "Cancel a scheduled shift.", cancel_shift),
    commands.cmd("shifts no-show", "Mark a scheduled shift as no-show.", no_show_shift),
)
