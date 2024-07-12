"""Match officials: certification, assignment caps, and match fees.

Rules unique to this slice:
- An official works only while certified: the assignment must end
  on or before ``certification_expires_at``, checked inside the
  write transaction against the explicit assignment dates.
- Grades gate roles. A linesperson-grade official may not referee,
  and only the top grade may work a final; the catalogue command
  publishes the matrix so assigners see it before they try.
- Nobody works overlapping games, more than two games in one day,
  or a second game starting less than ninety minutes after the
  first ends on the same day (skates, food, and a clear head).
- The fee is computed, never typed: base by role, uplift by grade,
  plus travel at an exact cents-per-kilometre rate on whole
  kilometres. Payment is a manager action after completion, and
  the paid amount must equal the computed fee to the cent.
- Names, emails, and fees are personal/financial data: register,
  assignment lists, expiring certifications, and the fee report
  need a manager. Assigning and completing need an operator.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

GRADES = ("linesperson", "referee", "senior_referee")
ROLES = ("linesperson", "referee", "goal_judge", "timekeeper")
ROLE_MIN_GRADE = {
    "linesperson": 0,
    "goal_judge": 0,
    "timekeeper": 0,
    "referee": 1,
}
BASE_FEE_CENTS = {
    "linesperson": 4_500,
    "referee": 7_500,
    "goal_judge": 3_000,
    "timekeeper": 3_000,
}
GRADE_UPLIFT_PCT = {"linesperson": 0, "referee": 10, "senior_referee": 25}
TRAVEL_CENTS_PER_KM = 45
MAX_GAMES_PER_DAY = 2
MIN_REST_MINUTES = 90
LIVE = ("assigned", "completed", "paid")


def fee_cents(grade: str, role: str, travel_km: int, is_final: bool) -> int:
    """Exact fee: role base, grade uplift, final premium, travel."""
    if role not in BASE_FEE_CENTS:
        raise ValidationError(f"unknown officiating role {role!r}")
    if grade not in GRADE_UPLIFT_PCT:
        raise ValidationError(f"unknown official grade {grade!r}")
    if travel_km < 0:
        raise ValidationError("travel_km must not be negative")
    base = BASE_FEE_CENTS[role]
    uplift = base * GRADE_UPLIFT_PCT[grade] // 100
    premium = base // 2 if is_final else 0
    return base + uplift + premium + travel_km * TRAVEL_CENTS_PER_KM


def _validate_official(_store: Store, values: Record) -> None:
    certified = parse_ts(str(values["certified_at"]), "certified_at")
    expires = parse_ts(str(values["certification_expires_at"]), "certification_expires_at")
    if expires <= certified:
        raise ValidationError("certification must expire after it was granted")


def _validate_assignment(store: Store, values: Record) -> None:
    official = store.get("officials", int(values["official_id"]))
    if values["status"] == "assigned" and official["status"] != "active":
        raise ConflictError(f"official #{official['id']} is {official['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "official assignment")
    if ends > parse_ts(str(official["certification_expires_at"])):
        raise ConflictError("game ends after the official's certification expires")
    grade_rank = GRADES.index(str(official["grade"]))
    if grade_rank < ROLE_MIN_GRADE[str(values["role"])]:
        raise ConflictError(f"a {official['grade']} may not work as {values['role']}")
    if int(values["is_final"]) and grade_rank < len(GRADES) - 1:
        raise ConflictError("only a senior_referee may work a final")
    same_day = 0
    for other in store.list("official_assignments", where={"official_id": official["id"]}):
        if other["status"] not in LIVE or values.get("id") == other["id"]:
            continue
        other_start = parse_ts(str(other["starts_at"]))
        other_end = parse_ts(str(other["ends_at"]))
        if starts < other_end and other_start < ends:
            raise ConflictError(f"overlaps assignment #{other['id']}")
        if other_start.date() != starts.date():
            continue
        same_day += 1
        gap = minutes_between(other_end, starts) if other_end <= starts else None
        if gap is not None and gap < MIN_REST_MINUTES:
            raise ConflictError(
                f"needs {MIN_REST_MINUTES} minutes rest after assignment #{other['id']}"
            )
        gap_before = minutes_between(ends, other_start) if ends <= other_start else None
        if gap_before is not None and gap_before < MIN_REST_MINUTES:
            raise ConflictError(
                f"needs {MIN_REST_MINUTES} minutes rest before assignment #{other['id']}"
            )
    if same_day >= MAX_GAMES_PER_DAY:
        raise ConflictError(f"already working {MAX_GAMES_PER_DAY} games that day")


def _price_assignment(store: Store, values: Record) -> None:
    _validate_assignment(store, values)
    official = store.get("officials", int(values["official_id"]))
    values["fee_cents"] = fee_cents(
        str(official["grade"]),
        str(values["role"]),
        int(values["travel_km"]),
        bool(int(values["is_final"])),
    )


OFFICIAL_SPEC = Spec(
    table="officials",
    fields=(
        text("name"),
        email("email"),
        text("grade", choices=GRADES),
        stamp("certified_at"),
        stamp("certification_expires_at"),
        status("active", ("active", "suspended", "retired")),
    ),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_validate_official,
)

ASSIGNMENT_SPEC = Spec(
    table="official_assignments",
    fields=(
        ref("official_id"),
        text("fixture", max_length=60),
        text("role", choices=ROLES),
        stamp("starts_at"),
        stamp("ends_at"),
        count("travel_km", maximum=2_000, default=0),
        count("is_final", maximum=1, default=0),
        money("fee_cents", default=0),
        money("paid_cents", default=0),
        status("assigned", ("assigned", "completed", "paid", "declined", "cancelled")),
    ),
    transitions={
        "assigned": ("completed", "declined", "cancelled"),
        "completed": ("paid",),
    },
    before_create=_price_assignment,
    before_update=_validate_assignment,
)

SPECS = {spec.table: spec for spec in (OFFICIAL_SPEC, ASSIGNMENT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Grade/role matrix and fee table; no names, viewer-safe."""
    return {
        "grades": list(GRADES),
        "roles": list(ROLES),
        "role_min_grade": {role: GRADES[rank] for role, rank in ROLE_MIN_GRADE.items()},
        "base_fee_cents": dict(BASE_FEE_CENTS),
        "grade_uplift_pct": dict(GRADE_UPLIFT_PCT),
        "travel_cents_per_km": TRAVEL_CENTS_PER_KM,
        "max_games_per_day": MAX_GAMES_PER_DAY,
        "min_rest_minutes": MIN_REST_MINUTES,
    }


add_official = commands.creator(
    "officials", ("name", "email", "grade", "certified_at", "certification_expires_at")
)
list_officials = commands.lister("officials", order="name", filters=("grade", "status"))
show_official = commands.shower("officials")
list_assignments = commands.lister(
    "official_assignments", order="starts_at", filters=("role", "status")
)


@commands.options("official_id", "fixture", "role", "starts_at", "ends_at", "travel_km", "is_final")
def assign(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "official_id": commands.require_int(args, "official_id"),
        "fixture": commands.require(args, "fixture"),
        "role": commands.require(args, "role"),
        "starts_at": commands.require(args, "starts_at"),
        "ends_at": commands.require(args, "ends_at"),
        "travel_km": commands.optional_int(args, "travel_km", 0),
        "is_final": 1 if commands.flag_value(args, "is_final") else 0,
    }
    return ctx.store.create("official_assignments", values)


@commands.options("id", "at")
def complete(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "official_assignments", args, ("assigned",), "assignment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["ends_at"])):
        raise ConflictError("game has not ended; it cannot be completed yet")
    return ctx.store.transition("official_assignments", int(entry["id"]), "completed")


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    """Manager pays exactly the computed fee; no partial match fees."""
    entry = commands.get_guarded(
        ctx, "official_assignments", args, ("completed",), "assignment #{id} is {status}"
    )
    amount = commands.require_payment_cents(args)
    if amount != int(entry["fee_cents"]):
        raise ValidationError(
            f"payment must equal the computed fee {entry['fee_cents']} cents: {amount}"
        )
    return ctx.store.transition(
        "official_assignments", int(entry["id"]), "paid", {"paid_cents": amount}
    )


@commands.options("id", "at")
def decline(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "official_assignments", args, ("assigned",), "assignment #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at >= parse_ts(str(entry["starts_at"])) - timedelta(hours=12):
        raise ConflictError("declining inside 12 hours needs a manager cancellation")
    return ctx.store.transition("official_assignments", int(entry["id"]), "declined")


@commands.options("id", "status", "at")
def set_status(ctx: commands.Context, args: commands.Args) -> Record:
    commands.require_date(args, "at")
    target = commands.require(args, "status")
    if target not in ("active", "suspended", "retired"):
        raise ValidationError(f"status must be active, suspended, or retired: {target!r}")
    return ctx.store.transition("officials", commands.require_int(args, "id"), target)


@commands.options("at", "days")
def expiring(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Active officials whose certification lapses soon (manager)."""
    at, _days, horizon = commands.horizon(args)
    rows: list[Record] = []
    for row in ctx.store.list("officials", where={"status": "active"}, order="name"):
        expires = parse_ts(str(row["certification_expires_at"]))
        if at <= expires <= horizon:
            row["days_left"] = (expires - at).days
            rows.append(row)
    return rows


@commands.options("from", "to")
def fees(ctx: commands.Context, args: commands.Args) -> Record:
    """Fees owed and paid per official over a window (manager)."""
    rows = commands.window_rows(ctx.store, "official_assignments", "starts_at", args)
    names = {int(row["id"]): str(row["name"]) for row in ctx.store.list("officials")}
    by_official: dict[str, Record] = {}
    for row in rows:
        if row["status"] not in ("completed", "paid"):
            continue
        name = names.get(int(row["official_id"]), f"#{row['official_id']}")
        bucket = by_official.setdefault(name, {"games": 0, "fee_cents": 0, "paid_cents": 0})
        bucket["games"] += 1
        bucket["fee_cents"] += int(row["fee_cents"])
        bucket["paid_cents"] += int(row["paid_cents"])
    owed = sum(
        int(row["fee_cents"]) - int(row["paid_cents"])
        for row in rows
        if row["status"] in ("completed", "paid")
    )
    return {"by_official": by_official, "outstanding_cents": owed}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = commands.window_rows(ctx.store, "official_assignments", "starts_at", args)
    return {
        "assignments": len(rows),
        "by_status": commands.by_status(rows),
        "finals": sum(int(row["is_final"]) for row in rows),
        "travel_km": sum(int(row["travel_km"]) for row in rows),
        "officials_active": ctx.store.count("officials", where={"status": "active"}),
    }


COMMANDS = (
    commands.cmd("officials catalogue", "Grade matrix and fee table.", catalogue),
    commands.cmd("officials add", "Register an official (manager).", add_official),
    commands.cmd("officials list", "List officials (names, manager).", list_officials),
    commands.cmd("officials show", "Show one official (manager).", show_official),
    commands.cmd("officials assign", "Assign a game within caps.", assign),
    commands.cmd("officials assignments", "List assignments (manager).", list_assignments),
    commands.cmd("officials complete", "Complete a worked game.", complete),
    commands.cmd("officials pay", "Pay the exact computed fee (manager).", pay),
    commands.cmd("officials decline", "Decline at least 12 hours ahead.", decline),
    commands.cmd("officials status", "Suspend, reinstate, or retire (manager).", set_status),
    commands.cmd("officials expiring", "Certifications lapsing soon (manager).", expiring),
    commands.cmd("officials fees", "Fees owed and paid (manager).", fees),
    commands.cmd("officials summary", "Assignment totals (manager).", summary),
)
