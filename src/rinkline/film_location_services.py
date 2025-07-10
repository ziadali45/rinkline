"""Service layer for film_location: specs, pure rules, and domain logic.

Split from ``film_location`` (film location hire: the rink as a shooting set) so the
declarative and transactional half reads separately from the CLI
wiring; ``film_location`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

SHOOT_DAY_HOURS = 12
LARGE_CREW_HEADS = 50
LARGE_CREW_BASIS_POINTS = 2_500
DEPOSIT_BASIS_POINTS = 3_000
MAX_CREW = 400
MAX_POWER_TENTHS_KW = 5_000
OVER_DRAW_READINGS = 3
EXCESS_CHARGE_CENTS = 25_000
LATE_CANCEL_DAYS = 7
AREAS = ("ice", "lobby", "roof", "car_park", "plant_room")
SHOOT_STATUSES = ("enquiry", "booked", "shooting", "wrapped", "cancelled")
DAMAGE_STATUSES = ("assessed", "settled", "waived")


def shoot_days(starts_at: str, ends_at: str) -> int:
    """Started twelve-hour blocks in the window, at least one."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must sit after starts_at")
    seconds = int((ends - starts).total_seconds())
    block = SHOOT_DAY_HOURS * 3600
    return -(-seconds // block)


def hire_cents(days: int, daily_fee_cents: int, crew_size: int) -> int:
    """Days at the fee, plus a quarter again for a large crew."""
    if days <= 0 or daily_fee_cents <= 0:
        raise ValidationError("days and daily_fee_cents must be positive")
    if not 1 <= crew_size <= MAX_CREW:
        raise ValidationError(f"crew_size must be 1-{MAX_CREW}")
    base = days * daily_fee_cents
    if crew_size > LARGE_CREW_HEADS:
        base += -(-base * LARGE_CREW_BASIS_POINTS // 10_000)
    return base


def deposit_cents(hire: int) -> int:
    """Thirty percent of the hire, rounded up to the cent."""
    if hire <= 0:
        raise ValidationError("hire must be positive")
    return -(-hire * DEPOSIT_BASIS_POINTS // 10_000)


def cancel_refund_cents(deposit_paid: int, starts_at: str, cancelled_at: str) -> int:
    """Full deposit back outside a week; nothing inside it."""
    if deposit_paid < 0:
        raise ValidationError("deposit_paid cannot be negative")
    starts = parse_ts(starts_at, "starts_at")
    cancelled = parse_ts(cancelled_at, "cancelled_at")
    if cancelled > starts:
        raise ValidationError("a shoot cannot be cancelled after it starts")
    if starts - cancelled < timedelta(days=LATE_CANCEL_DAYS):
        return 0
    return deposit_paid


def _check_shoot(store: Store, values: Record) -> None:
    days = shoot_days(str(values["starts_at"]), str(values["ends_at"]))
    if days > 14:
        raise ValidationError("a single shoot booking runs at most fourteen shoot days")
    hire_cents(days, int(values["daily_fee_cents"]), int(values["crew_size"]))
    clash = store.overlapping(
        "film_shoots",
        parse_ts(str(values["starts_at"]), "starts_at"),
        parse_ts(str(values["ends_at"]), "ends_at"),
        where={"area": values["area"]},
        exclude_id=values.get("id"),
        skip_statuses=("cancelled", "wrapped"),
    )
    if clash is not None:
        raise ConflictError(
            f"the {values['area']} is already booked by {clash['production_company']!r} "
            f"from {clash['starts_at']} to {clash['ends_at']}"
        )


def _check_damage(store: Store, values: Record) -> None:
    shoot = store.get("film_shoots", int(values["shoot_id"]))
    if shoot["status"] in ("wrapped", "cancelled"):
        raise ConflictError(f"shoot #{shoot['id']} is {shoot['status']}; damage is closed")
    if len(str(values["description"]).strip()) < 10:
        raise ValidationError("damage description needs at least 10 characters")


SHOOT_SPEC = spec(
    "film_shoots",
    production_company=text(max_length=100),
    contact_email=email(),
    area=text(choices=AREAS),
    starts_at=stamp(),
    ends_at=stamp(),
    crew_size=count(minimum=1, maximum=MAX_CREW),
    daily_fee_cents=count(minimum=1, maximum=100_000_000),
    contracted_power_tenths_kw=count(minimum=1, maximum=MAX_POWER_TENTHS_KW),
    status=status("enquiry", SHOOT_STATUSES),
    transitions={
        "enquiry": ("booked", "cancelled"),
        "booked": ("shooting", "cancelled"),
        "shooting": ("wrapped",),
    },
    validate=_check_shoot,
)

PAYMENT_SPEC = recorded_spec(
    "film_payments",
    shoot_id=ref(),
    amount_cents=count(minimum=1, maximum=100_000_000),
    paid_at=stamp(),
    method=text(choices=("card", "transfer")),
    operator_name=text(max_length=80),
)

DAMAGE_SPEC = spec(
    "film_damage",
    shoot_id=ref(),
    reported_at=stamp(),
    description=text(max_length=300),
    assessed_cents=count(minimum=1, maximum=100_000_000),
    status=status("assessed", DAMAGE_STATUSES),
    transitions={"assessed": ("settled", "waived")},
    validate=_check_damage,
)

POWER_SPEC = recorded_spec(
    "film_power_readings",
    shoot_id=ref(),
    recorded_at=stamp(),
    draw_tenths_kw=count(maximum=MAX_POWER_TENTHS_KW * 2),
    operator_name=text(max_length=80),
)

SPECS = specs_of(SHOOT_SPEC, PAYMENT_SPEC, DAMAGE_SPEC, POWER_SPEC)


def quote_shoot(store: Store, shoot_id: int) -> Record:
    """The computed hire and deposit for one shoot enquiry."""
    shoot = store.get("film_shoots", shoot_id)
    days = shoot_days(str(shoot["starts_at"]), str(shoot["ends_at"]))
    hire = hire_cents(days, int(shoot["daily_fee_cents"]), int(shoot["crew_size"]))
    return {
        "shoot_id": shoot_id,
        "shoot_days": days,
        "hire_cents": hire,
        "deposit_cents": deposit_cents(hire),
        "large_crew": int(shoot["crew_size"]) > LARGE_CREW_HEADS,
    }


def _paid(store: Store, shoot_id: int) -> int:
    return store.sum_field(
        "film_payments", "amount_cents", {"shoot_id": shoot_id, "status": "recorded"}
    )


def _open_damage(store: Store, shoot_id: int) -> int:
    return store.sum_field(
        "film_damage", "assessed_cents", {"shoot_id": shoot_id, "status": "assessed"}
    )


def _over_draws(store: Store, shoot: Record) -> int:
    limit = int(shoot["contracted_power_tenths_kw"])
    return sum(
        1
        for row in store.list(
            "film_power_readings", where={"shoot_id": shoot["id"], "status": "recorded"}
        )
        if int(row["draw_tenths_kw"]) > limit
    )


def shoot_position(store: Store, shoot_id: int) -> Record:
    """One shoot: quote, paid, damage, power, and what wrapping needs."""
    shoot = store.get("film_shoots", shoot_id)
    quote = quote_shoot(store, shoot_id)
    over = _over_draws(store, shoot)
    excess = EXCESS_CHARGE_CENTS if over >= OVER_DRAW_READINGS else 0
    owed = int(quote["hire_cents"]) + _open_damage(store, shoot_id) + excess
    return {
        "shoot_id": shoot_id,
        "status": shoot["status"],
        "area": shoot["area"],
        "shoot_days": quote["shoot_days"],
        "hire_cents": quote["hire_cents"],
        "deposit_cents": quote["deposit_cents"],
        "paid_cents": _paid(store, shoot_id),
        "open_damage_cents": _open_damage(store, shoot_id),
        "over_draw_readings": over,
        "excess_charge_cents": excess,
        "outstanding_cents": max(0, owed - _paid(store, shoot_id)),
    }


def pay_shoot(
    store: Store, shoot_id: int, amount_cents: int, paid_at: str, method: str, operator: str
) -> Record:
    """Record a production payment, capped at hire plus open damage."""
    store.get_in("film_shoots", shoot_id, ("enquiry", "booked", "shooting"), "shoot")
    position = shoot_position(store, shoot_id)
    if amount_cents > int(position["outstanding_cents"]):
        raise ValidationError(
            f"payment passes the {position['outstanding_cents']} cents outstanding"
        )
    return store.add(
        "film_payments",
        shoot_id=shoot_id,
        amount_cents=amount_cents,
        paid_at=paid_at,
        method=method,
        operator_name=operator,
    )


def book_shoot(store: Store, shoot_id: int) -> Record:
    """Confirm a shoot once the deposit is actually recorded."""
    store.get_in("film_shoots", shoot_id, ("enquiry",), "shoot")
    position = shoot_position(store, shoot_id)
    if int(position["paid_cents"]) < int(position["deposit_cents"]):
        raise ConflictError(
            f"deposit is {position['deposit_cents']} cents, only {position['paid_cents']} paid"
        )
    return store.transition("film_shoots", shoot_id, "booked")


def cancel_shoot(store: Store, shoot_id: int, cancelled_at: str) -> Record:
    """Cancel before the start; the deposit refund follows the week rule."""
    shoot = store.get_in("film_shoots", shoot_id, ("enquiry", "booked"), "shoot")
    refund = cancel_refund_cents(
        min(_paid(store, shoot_id), int(quote_shoot(store, shoot_id)["deposit_cents"])),
        str(shoot["starts_at"]),
        cancelled_at,
    )
    updated = store.transition("film_shoots", shoot_id, "cancelled")
    updated["deposit_refund_cents"] = refund
    return updated


def wrap_shoot(store: Store, shoot_id: int, at: str) -> Record:
    """Wrap once the window is over and nothing is outstanding."""
    shoot = store.get_in("film_shoots", shoot_id, ("shooting",), "shoot")
    if parse_ts(at, "at") < parse_ts(str(shoot["ends_at"]), "ends_at"):
        raise ConflictError(f"shoot runs until {shoot['ends_at']}")
    position = shoot_position(store, shoot_id)
    if int(position["outstanding_cents"]) > 0:
        raise ConflictError(f"shoot #{shoot_id} still owes {position['outstanding_cents']} cents")
    return store.transition("film_shoots", shoot_id, "wrapped")


def log_power(
    store: Store, shoot_id: int, recorded_at: str, draw_tenths_kw: int, operator: str
) -> Record:
    """Log a draw reading against a live shoot, operator from the actor."""
    store.get_in("film_shoots", shoot_id, ("booked", "shooting"), "shoot")
    return store.add(
        "film_power_readings",
        shoot_id=shoot_id,
        recorded_at=recorded_at,
        draw_tenths_kw=draw_tenths_kw,
        operator_name=operator,
    )


def film_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Shoots, hire value, damage, and power breaches over a window."""
    w = store.window(start, end)
    shoots = w.rows("film_shoots", "starts_at")
    hire = sum(int(quote_shoot(store, int(row["id"]))["hire_cents"]) for row in shoots)
    return {
        "shoots": len(shoots),
        "shoots_by_status": w.groups("film_shoots", "status", SHOOT_STATUSES),
        "shoots_by_area": w.groups("film_shoots", "area", AREAS, window_field="starts_at"),
        "hire_cents": hire,
        "paid_cents": w.total("film_payments", "amount_cents", "paid_at"),
        "damage_assessed_cents": w.total("film_damage", "assessed_cents", "reported_at"),
        "power_readings": w.count("film_power_readings", "recorded_at"),
        "over_draw_shoots": sum(1 for row in shoots if _over_draws(store, row) > 0),
    }
