"""Staff clocking, paid hours, coverage, and time-off requests.

Clock-in/out, shift swaps, the hours report, and coverage moved
here from ``staff`` so that module keeps the roster and shift
scheduling; this module owns time actually worked and time away.

Time-off rules unique to this slice:
- Leave runs in whole days between explicit start and end dates:
  a partial day rounds up, because cover is rostered by the day.
- Annual leave is capped at 25 approved days in the calendar year
  the leave starts, sick leave at 10; unpaid leave is uncapped but
  still recorded. Pending requests do not consume the allowance
  until a manager approves them, and approval re-checks the cap.
- One person cannot hold two overlapping live requests, whatever
  the kind, so the same week is never double-counted.
- Approving annual or unpaid leave is refused while scheduled
  shifts sit inside it: cancel or swap those shifts first. Sick
  leave approves anyway and names the shifts it displaces, because
  illness does not wait for the roster to be tidy.
- Decisions stamp the deciding manager and an explicit decision
  date. Reasons are sensitive: listing requests and the balance
  report need a manager.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

AREAS = ("ice", "rentals", "concessions", "front_desk", "plant")
PLAIN_MINUTES = 480
EARLY_CLOCK_MINUTES = 30
# Minimum scheduled heads per area on a day before coverage flags it.
MIN_COVERAGE = {"ice": 1, "rentals": 1, "concessions": 1, "front_desk": 1, "plant": 1}

LEAVE_KINDS = ("annual", "sick", "unpaid")
ANNUAL_ALLOWANCE_DAYS = 25
SICK_ALLOWANCE_DAYS = 10
LIVE_LEAVE_STATUSES = ("requested", "approved")


def paid_minutes(shift: Record) -> int:
    """Clocked minutes less the unpaid break; zero until clocked out."""
    if not shift.get("clocked_in_at") or not shift.get("clocked_out_at"):
        return 0
    span = minutes_between(
        parse_ts(str(shift["clocked_in_at"])), parse_ts(str(shift["clocked_out_at"]))
    )
    return max(0, int(span) - int(shift["break_minutes"]))


def pay_cents(hourly_wage_cents: int, paid: int) -> int:
    """Exact pay: plain rate to 480 minutes, time-and-a-half after.

    Computed in half-cents so the overtime half never floats:
    numerator is (plain*2 + overtime*3) * wage, over 120 minutes.
    """
    if paid < 0 or hourly_wage_cents < 0:
        raise ValidationError("pay inputs must not be negative")
    plain = min(paid, PLAIN_MINUTES)
    overtime = paid - plain
    numerator = (plain * 2 + overtime * 3) * hourly_wage_cents
    return (numerator + 60) // 120  # half-up to the cent


def leave_days(starts_at: str, ends_at: str) -> int:
    """Whole days of leave, partial days rounded up."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "time off")
    return math.ceil((ends - starts).total_seconds() / 86_400)


def allowance_days(kind: str) -> int | None:
    if kind == "annual":
        return ANNUAL_ALLOWANCE_DAYS
    if kind == "sick":
        return SICK_ALLOWANCE_DAYS
    return None


def _validate_time_off(store: Store, values: Record) -> None:
    member = store.get("staff_members", int(values["staff_id"]))
    if member["status"] == "inactive":
        raise ConflictError(f"staff member {member['name']!r} is inactive")
    values["days"] = leave_days(str(values["starts_at"]), str(values["ends_at"]))
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for other in store.list("staff_time_off", where={"staff_id": values["staff_id"]}):
        if other["status"] not in LIVE_LEAVE_STATUSES or other["id"] == values.get("id"):
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end and other_start < ends:
            raise ConflictError(f"overlaps time-off request #{other['id']} ({other['kind']})")


TIME_OFF_SPEC = Spec(
    table="staff_time_off",
    fields=(
        ref("staff_id"),
        stamp("starts_at"),
        stamp("ends_at"),
        text("kind", choices=LEAVE_KINDS, default="annual"),
        count("days", minimum=1, maximum=366, default=0),
        text("reason", 300, required=False, default=""),
        status("requested", ("requested", "approved", "denied", "cancelled")),
        text("decided_by", required=False),
        stamp("decided_at", required=False),
    ),
    transitions={
        "requested": ("approved", "denied", "cancelled"),
        "approved": ("cancelled",),
    },
    before_create=_validate_time_off,
)

SPECS = {TIME_OFF_SPEC.table: TIME_OFF_SPEC}

request_time_off = commands.creator(
    "staff_time_off", ("staff_id", "starts_at", "ends_at", "kind", "reason")
)
list_time_off = commands.lister(
    "staff_time_off", order="starts_at", filters=("kind", "status"), int_filters=("staff_id",)
)


def approved_days(store: Store, staff_id: int, kind: str, year: int) -> int:
    """Approved days of one kind starting in one calendar year."""
    total = 0
    for row in store.list("staff_time_off", where={"staff_id": staff_id, "kind": kind}):
        if row["status"] == "approved" and parse_ts(str(row["starts_at"])).year == year:
            total += int(row["days"])
    return total


def _clashing_shifts(store: Store, request: Record) -> list[int]:
    starts = parse_ts(str(request["starts_at"]))
    ends = parse_ts(str(request["ends_at"]))
    clashing: list[int] = []
    for shift in store.list("staff_shifts", where={"staff_id": request["staff_id"]}):
        if shift["status"] in ("cancelled", "no_show", "completed"):
            continue
        shift_start = parse_ts(str(shift["starts_at"]))
        shift_end = parse_ts(str(shift["ends_at"]))
        if starts < shift_end and shift_start < ends:
            clashing.append(int(shift["id"]))
    return clashing


@commands.options("id", "at")
def approve_time_off(ctx: commands.Context, args: commands.Args) -> Record:
    """Approve within allowance; sick leave names displaced shifts."""
    request = commands.get_guarded(
        ctx, "staff_time_off", args, ("requested",), "time-off request #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    kind = str(request["kind"])
    allowance = allowance_days(kind)
    if allowance is not None:
        year = parse_ts(str(request["starts_at"])).year
        used = approved_days(ctx.store, int(request["staff_id"]), kind, year)
        if used + int(request["days"]) > allowance:
            raise ValidationError(
                f"{kind} allowance is {allowance} days in {year}; {used} already approved"
            )
    clashing = _clashing_shifts(ctx.store, request)
    if clashing and kind != "sick":
        raise ConflictError(
            f"scheduled shift(s) {clashing} sit inside this leave; swap or cancel them first"
        )
    done = ctx.store.transition(
        "staff_time_off",
        int(request["id"]),
        "approved",
        {"decided_by": ctx.actor.name, "decided_at": format_ts(at)},
    )
    done["displaced_shift_ids"] = clashing
    return done


@commands.options("id", "at")
def deny_time_off(ctx: commands.Context, args: commands.Args) -> Record:
    request = commands.get_guarded(
        ctx, "staff_time_off", args, ("requested",), "time-off request #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    return ctx.store.transition(
        "staff_time_off",
        int(request["id"]),
        "denied",
        {"decided_by": ctx.actor.name, "decided_at": format_ts(at)},
    )


@commands.options("id", "at")
def cancel_time_off(ctx: commands.Context, args: commands.Args) -> Record:
    request = commands.get_guarded(
        ctx,
        "staff_time_off",
        args,
        LIVE_LEAVE_STATUSES,
        "time-off request #{id} is {status}",
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(request["starts_at"])):
        raise ConflictError("leave that has already started cannot be cancelled")
    return ctx.store.transition("staff_time_off", int(request["id"]), "cancelled")


@commands.options("staff_id", "year")
def leave_balance(ctx: commands.Context, args: commands.Args) -> Record:
    """Approved, pending, and remaining days per kind for one year."""
    member = ctx.store.get("staff_members", commands.require_int(args, "staff_id"))
    year = commands.require_int(args, "year")
    if not 2000 <= year <= 2100:
        raise ValidationError(f"year looks wrong: {year}")
    kinds: dict[str, Record] = {}
    for kind in LEAVE_KINDS:
        approved = approved_days(ctx.store, int(member["id"]), kind, year)
        pending = sum(
            int(row["days"])
            for row in ctx.store.list(
                "staff_time_off", where={"staff_id": member["id"], "kind": kind}
            )
            if row["status"] == "requested" and parse_ts(str(row["starts_at"])).year == year
        )
        allowance = allowance_days(kind)
        kinds[kind] = {
            "allowance_days": allowance,
            "approved_days": approved,
            "pending_days": pending,
            "remaining_days": None if allowance is None else allowance - approved,
        }
    return {"staff_id": member["id"], "name": member["name"], "year": year, "kinds": kinds}


@commands.options("id", "at")
def clock_in(ctx: commands.Context, args: commands.Args) -> Record:
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("scheduled",), "shift #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    starts = parse_ts(str(shift["starts_at"]))
    ends = parse_ts(str(shift["ends_at"]))
    if at < starts - timedelta(minutes=EARLY_CLOCK_MINUTES):
        raise ValidationError(f"clock-in opens {EARLY_CLOCK_MINUTES} minutes before the shift")
    if at >= ends:
        raise ValidationError("clock-in is after the shift ends")
    return ctx.store.transition(
        "staff_shifts", int(shift["id"]), "in_progress", {"clocked_in_at": format_ts(at)}
    )


@commands.options("id", "at", "break_minutes")
def clock_out(ctx: commands.Context, args: commands.Args) -> Record:
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("in_progress",), "shift #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    clocked_in = parse_ts(str(shift["clocked_in_at"]))
    if at <= clocked_in:
        raise ValidationError("clock-out must follow clock-in")
    break_minutes = commands.optional_int(args, "break_minutes", 0)
    if break_minutes >= minutes_between(clocked_in, at):
        raise ValidationError("break_minutes must fit inside the clocked span")
    done = ctx.store.transition(
        "staff_shifts",
        int(shift["id"]),
        "completed",
        {"clocked_out_at": format_ts(at), "break_minutes": break_minutes},
    )
    member = ctx.store.get("staff_members", int(done["staff_id"]))
    done["paid_minutes"] = paid_minutes(done)
    done["pay_cents"] = pay_cents(int(member["hourly_wage_cents"]), done["paid_minutes"])
    return done


@commands.options("id", "to_staff_id")
def swap_shift(ctx: commands.Context, args: commands.Args) -> Record:
    """Reassign a scheduled shift; overlap and cap rules re-run."""
    shift = commands.get_guarded(
        ctx, "staff_shifts", args, ("scheduled",), "shift #{id} is {status}"
    )
    target = commands.require_int(args, "to_staff_id")
    if target == int(shift["staff_id"]):
        raise ValidationError("to_staff_id already holds this shift")
    return ctx.store.update("staff_shifts", int(shift["id"]), {"staff_id": target})


@commands.options("from", "to")
def hours(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Paid minutes and exact pay per person over an explicit window."""
    start, end = commands.date_window(args)
    rows: dict[int, Record] = {}
    for shift in ctx.store.list("staff_shifts", order="starts_at"):
        if shift["status"] != "completed":
            continue
        starts = parse_ts(str(shift["starts_at"]))
        if not start <= starts < end:
            continue
        member = ctx.store.get("staff_members", int(shift["staff_id"]))
        row = rows.setdefault(
            int(member["id"]),
            {
                "staff_id": member["id"],
                "name": member["name"],
                "shifts": 0,
                "paid_minutes": 0,
                "pay_cents": 0,
            },
        )
        paid = paid_minutes(shift)
        row["shifts"] += 1
        row["paid_minutes"] += paid
        row["pay_cents"] += pay_cents(int(member["hourly_wage_cents"]), paid)
    return sorted(rows.values(), key=lambda row: str(row["name"]))


@commands.options("at")
def coverage(ctx: commands.Context, args: commands.Args) -> Record:
    """Scheduled heads per area on the UTC day containing ``--at``."""
    day = commands.require_date(args, "at").replace(hour=0, minute=0, second=0, microsecond=0)
    counts = dict.fromkeys(AREAS, 0)
    for shift in ctx.store.list("staff_shifts"):
        if shift["status"] in ("cancelled", "no_show"):
            continue
        starts = parse_ts(str(shift["starts_at"]))
        if day <= starts < day + timedelta(days=1):
            counts[str(shift["area"])] += 1
    understaffed = [area for area in AREAS if counts[area] < MIN_COVERAGE[area]]
    return {
        "date": format_ts(day),
        "scheduled_by_area": counts,
        "understaffed_areas": understaffed,
    }


COMMANDS = (
    commands.cmd("shifts clock-in", "Clock in near the shift start.", clock_in),
    commands.cmd("shifts clock-out", "Clock out; exact pay computed.", clock_out),
    commands.cmd("shifts swap", "Reassign a shift to another member.", swap_shift),
    commands.cmd("staff hours", "Paid minutes and pay over a window (manager).", hours),
    commands.cmd("shifts coverage", "Scheduled heads per area for a day.", coverage),
    commands.cmd("staff timeoff-request", "Request time off in whole days.", request_time_off),
    commands.cmd("staff timeoff-list", "List time-off requests (manager).", list_time_off),
    commands.cmd("staff timeoff-approve", "Approve within the allowance.", approve_time_off),
    commands.cmd("staff timeoff-deny", "Deny a time-off request.", deny_time_off),
    commands.cmd("staff timeoff-cancel", "Cancel leave before it starts.", cancel_time_off),
    commands.cmd("staff timeoff-balance", "Leave balance for a year (manager).", leave_balance),
)
