"""Skate rental lifecycle and measured skate fittings.

Rent and return moved here from ``rentals`` so that module keeps
the pair register; this module owns skates going out, coming back,
and being fitted to a measured foot before anyone buys.

Fitting rules unique to this slice:
- A fitting measures foot length and width in exact millimetres.
  The recommended EU size comes from length with 10 mm of toe
  room, rounded up to the next half size, exactly as rentals
  recommend; the model comes from the width ratio, because a
  long narrow foot and a long wide foot need different boots at
  the same size. Under 37% is a narrow last, 37-42% regular,
  over 42% wide, and a high or low arch adds the matching insole
  to the recommendation rather than hiding in free text.
- Width must be less than length and both inside human ranges,
  so a transposed measurement is refused instead of fitted.
- Every fitting gets a 30-day follow-up: the outcome (purchased,
  adjusted, or no purchase) is recorded against the original
  measurement, and the summary reports conversion honestly.
  Customer names are personal data, so fitting reads need an
  operator and the conversion summary a manager.
"""

from __future__ import annotations

import math
from datetime import timedelta

from rinkline import commands
from rinkline.dates import add_minutes, format_ts, minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, count, stamp, status, text

MIN_SIZE_EU = 25.0
MAX_SIZE_EU = 48.0
LATE_FEE_CENTS_PER_HOUR = 150
RENTAL_HOURS = 3.0

ARCHES = ("low", "medium", "high")
NARROW_RATIO = 0.37
WIDE_RATIO = 0.42
FOLLOW_UP_DAYS = 30
OUTCOMES = ("purchased", "adjusted", "no_purchase")


def check_size_eu(size: float) -> float:
    if not MIN_SIZE_EU <= size <= MAX_SIZE_EU:
        raise ValidationError(f"size_eu must be {MIN_SIZE_EU:g}-{MAX_SIZE_EU:g}: {size:g}")
    if abs(size * 2 - round(size * 2)) > 1e-9:
        raise ValidationError(f"size_eu comes in half steps: {size:g}")
    return size


def recommend_size_eu(foot_mm: float) -> float:
    """Smallest half size that leaves 10 mm of toe room."""
    if not 150 <= foot_mm <= 320:
        raise ValidationError(f"foot_mm looks wrong for a skater: {foot_mm:g}")
    raw = (foot_mm + 10.0) / 6.67
    return check_size_eu(math.ceil(raw * 2) / 2)


def late_fee_cents(due_at: str, returned_at: str) -> int:
    overdue_minutes = minutes_between(parse_ts(due_at), parse_ts(returned_at))
    if overdue_minutes <= 0:
        return 0
    return math.ceil(overdue_minutes / 60.0) * LATE_FEE_CENTS_PER_HOUR


def recommended_model(foot_length_mm: int, foot_width_mm: int, arch: str) -> str:
    """Boot last from the width ratio, insole from the arch."""
    if arch not in ARCHES:
        raise ValidationError(f"arch must be one of {', '.join(ARCHES)}: {arch!r}")
    ratio = foot_width_mm / foot_length_mm
    if ratio < NARROW_RATIO:
        last = "narrow last"
    elif ratio <= WIDE_RATIO:
        last = "regular last"
    else:
        last = "wide last"
    if arch == "high":
        return f"{last} with high-arch insole"
    if arch == "low":
        return f"{last} with low-arch insole"
    return last


def _validate_fitting(_store: Store, values: Record) -> None:
    length = int(values["foot_length_mm"])
    width = int(values["foot_width_mm"])
    if width >= length:
        raise ValidationError(f"foot_width_mm {width} must be less than foot_length_mm {length}")
    values["recommended_size_eu"] = recommend_size_eu(float(length))
    values["recommended_model"] = recommended_model(length, width, str(values["arch"]))


FITTING_SPEC = Spec(
    table="skate_fittings",
    fields=(
        text("customer_name"),
        count("foot_length_mm", minimum=150, maximum=320),
        count("foot_width_mm", minimum=60, maximum=160),
        text("arch", choices=ARCHES, default="medium"),
        Field("recommended_size_eu", "float", default=0),
        text("recommended_model", 120, required=False, default=""),
        stamp("fitted_at"),
        text("fitter_name"),
        status("recorded", ("recorded", "purchased", "adjusted", "no_purchase")),
        text("notes", 300, required=False, default=""),
    ),
    transitions={"recorded": OUTCOMES},
    before_create=_validate_fitting,
)

SPECS = {FITTING_SPEC.table: FITTING_SPEC}

list_fittings = commands.lister("skate_fittings", order="fitted_at", filters=("status", "arch"))


@commands.options("customer_name", "foot_length_mm", "foot_width_mm", "arch", "fitted_at", "notes")
def record_fitting(ctx: commands.Context, args: commands.Args) -> Record:
    """Measure a foot; size and model recommendations are computed."""
    entry = ctx.store.create(
        "skate_fittings",
        {
            "customer_name": commands.require(args, "customer_name"),
            "foot_length_mm": commands.require_int(args, "foot_length_mm"),
            "foot_width_mm": commands.require_int(args, "foot_width_mm"),
            "arch": args.get("arch", "medium"),
            "fitted_at": commands.require(args, "fitted_at"),
            "fitter_name": ctx.actor.name,
            "notes": args.get("notes", ""),
        },
    )
    entry["follow_up_at"] = format_ts(
        parse_ts(str(entry["fitted_at"])) + timedelta(days=FOLLOW_UP_DAYS)
    )
    entry["width_ratio"] = round(int(entry["foot_width_mm"]) / int(entry["foot_length_mm"]), 4)
    return entry


@commands.options("customer_name")
def fitting_history(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Every fitting for one customer, oldest first."""
    name = commands.require(args, "customer_name").lower()
    return [
        row
        for row in ctx.store.list("skate_fittings", order="fitted_at")
        if str(row["customer_name"]).lower() == name
    ]


@commands.options("id", "outcome", "at")
def fitting_follow_up(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "skate_fittings", args, ("recorded",), "fitting #{id} is {status}"
    )
    outcome = commands.require(args, "outcome")
    if outcome not in OUTCOMES:
        raise ValidationError(f"outcome must be one of {', '.join(OUTCOMES)}: {outcome!r}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["fitted_at"])):
        raise ValidationError("follow-up is before the fitting")
    return ctx.store.transition("skate_fittings", int(entry["id"]), outcome)


@commands.options("at")
def fittings_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Recorded fittings whose 30-day follow-up has come due."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for row in ctx.store.list("skate_fittings", order="fitted_at"):
        if row["status"] != "recorded":
            continue
        due = parse_ts(str(row["fitted_at"])) + timedelta(days=FOLLOW_UP_DAYS)
        if due <= at:
            row["follow_up_at"] = format_ts(due)
            row["days_overdue"] = (at - due).days
            rows.append(row)
    return rows


@commands.options("from", "to")
def fitting_summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Fitting outcomes and conversion over a window (manager)."""
    start, end = commands.date_window(args)
    rows = [
        row
        for row in ctx.store.list("skate_fittings", order="fitted_at")
        if start <= parse_ts(str(row["fitted_at"])) < end
    ]
    by_status = commands.by_status(rows)
    settled = sum(by_status.get(outcome, 0) for outcome in OUTCOMES)
    return {
        "fittings": len(rows),
        "by_status": by_status,
        "conversion_rate": (round(by_status.get("purchased", 0) / settled, 4) if settled else None),
        "average_foot_length_mm": (
            round(sum(int(row["foot_length_mm"]) for row in rows) / len(rows), 1) if rows else None
        ),
    }


@commands.options("pair_id", "customer_name", "rented_at", "due_at")
def rent(ctx: commands.Context, args: commands.Args) -> Record:
    rented_at = commands.require(args, "rented_at")  # explicit, never the clock
    due = args.get("due_at") or format_ts(
        add_minutes(parse_ts(rented_at, "rented_at"), RENTAL_HOURS * 60)
    )
    with ctx.store.transaction():
        rental = ctx.store.create(
            "rentals",
            {
                "pair_id": commands.require(args, "pair_id"),
                "customer_name": commands.require(args, "customer_name"),
                "rented_at": rented_at,
                "due_at": due,
            },
        )
        ctx.store.transition("skate_pairs", int(rental["pair_id"]), "rented")
    return rental


@commands.options("id", "returned_at", "damage_fee_cents")
def return_pair(ctx: commands.Context, args: commands.Args) -> Record:
    rental = ctx.store.get("rentals", commands.require_int(args, "id"))
    if rental["status"] != "out":
        raise ConflictError(f"rental #{rental['id']} was already returned")
    returned_at = commands.require(args, "returned_at")  # explicit, never the clock
    damage_fee = commands.optional_int(args, "damage_fee_cents", 0)
    if damage_fee < 0:
        raise ValidationError("damage_fee_cents must be >= 0")
    with ctx.store.transaction():
        updated = ctx.store.transition(
            "rentals",
            int(rental["id"]),
            "returned",
            {
                "returned_at": returned_at,
                "late_fee_cents": late_fee_cents(str(rental["due_at"]), returned_at),
                "damage_fee_cents": damage_fee,
            },
        )
        pair_changes: dict[str, object] = {
            "status": "maintenance" if damage_fee > 0 else "available"
        }
        if damage_fee > 0:
            pair_changes["condition"] = "damaged"
        ctx.store.update("skate_pairs", int(rental["pair_id"]), pair_changes)
    return updated


COMMANDS = (
    commands.cmd("rentals rent", "Rent a pair out.", rent),
    commands.cmd("rentals return", "Return a pair; late/damage fees apply.", return_pair),
    commands.cmd("fittings record", "Measure a foot; size and model computed.", record_fitting),
    commands.cmd("fittings list", "List fittings by date (names sensitive).", list_fittings),
    commands.cmd("fittings history", "Fitting history for one customer.", fitting_history),
    commands.cmd("fittings follow-up", "Record a fitting outcome.", fitting_follow_up),
    commands.cmd("fittings due", "Fittings due their 30-day follow-up.", fittings_due),
    commands.cmd("fittings summary", "Fitting conversion over a window.", fitting_summary),
)
