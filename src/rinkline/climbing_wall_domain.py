"""Domain layer for the climbing wall: grades, fees, validators, specs.

Split from ``climbing_wall_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``climbing_wall`` wires the
CLI surface on top.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, overlaps, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg
from rinkline.units import notice_refund_cents

WALL_KINDS = ("boulder", "top_rope", "lead", "auto_belay")
ROUTE_GRADES = ("4", "5", "5+", "6a", "6a+", "6b", "6b+", "6c", "7a", "7b", "7c", "8a")
ROUTE_STATUSES = ("open", "closed", "stripped")
BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
HARNESS_SIZES = ("xs", "s", "m", "l", "xl")
HARNESS_STATUSES = ("available", "hired", "maintenance", "retired")
HIRE_STATUSES = ("hired", "returned", "lost")
BELAY_KNOTS = ("figure_eight", "bowline", "double_bowline")
BLOCK_MINUTES = 30
MAX_CLIMB_MINUTES = 480
ROUTE_LIFE_DAYS = 90
HARNESS_INSPECTION_DAYS = 180
BELAY_FRESH_MINUTES = 45
FALL_REVIEW_CM = 300
PEAK_UPLIFT_BASIS_POINTS = 12_500
# Climbers one lane holds at once: a boulder lane is a crowd, a
# roped lane is a climber and a belayer, an auto-belay is solo.
LANE_CAPACITY = {"boulder": 3, "top_rope": 2, "lead": 2, "auto_belay": 1}
# Harness hire money by size: bigger webbing, bigger deposit.
HARNESS_FEE_CENTS = {"xs": 300, "s": 350, "m": 400, "l": 450, "xl": 500}
HARNESS_DEPOSIT_CENTS = {"xs": 2_000, "s": 2_500, "m": 3_000, "l": 3_500, "xl": 4_000}


def grade_rank(grade: str) -> int:
    """Position of a route grade on the ladder, unknown refused."""
    if grade not in ROUTE_GRADES:
        raise ValidationError(f"grade must be one of {', '.join(ROUTE_GRADES)}: {grade!r}")
    return ROUTE_GRADES.index(grade)


def ascent_points(grade: str, topped: bool, attempts: int) -> int:
    """Points for one ascent: grade base, top bonus, attempt drag."""
    if attempts < 1:
        raise ValidationError("attempts must be positive")
    base = (grade_rank(grade) + 2) * 25
    earned = base + (50 if topped else 0) - (attempts - 1) * 10
    return max(earned, 5)


def climb_blocks(starts_at: str, ends_at: str) -> int:
    """Started half-hour blocks in a climbing window, exact."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "climbing booking")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_CLIMB_MINUTES:
        raise ValidationError(f"a booking runs at most {MAX_CLIMB_MINUTES} minutes: {minutes}")
    return (minutes + BLOCK_MINUTES - 1) // BLOCK_MINUTES


def climbing_fee_cents(
    block_cents: int, starts_at: str, ends_at: str, party_size: int, peak: bool
) -> int:
    """Fee per climber per started block; peak lifts by a quarter."""
    if block_cents < 1:
        raise ValidationError("block_cents must be positive")
    if party_size < 1:
        raise ValidationError("party_size must be positive")
    fee = climb_blocks(starts_at, ends_at) * party_size * block_cents
    if peak:
        fee = fee * PEAK_UPLIFT_BASIS_POINTS // 10_000
    return fee


def wall_capacity(kind: str, lanes: int) -> int:
    """Climbers a wall holds at once from its kind and lane count."""
    if kind not in LANE_CAPACITY:
        raise ValidationError(f"kind must be one of {', '.join(WALL_KINDS)}: {kind!r}")
    if lanes < 1:
        raise ValidationError("lanes must be positive")
    return LANE_CAPACITY[kind] * lanes


def route_retires_at(set_at: str) -> str:
    """When a route comes down, exact days after it was set."""
    return format_ts(parse_ts(set_at, "set_at") + timedelta(days=ROUTE_LIFE_DAYS))


def harness_due_at(inspected_at: str) -> str:
    """When a harness inspection lapses, exact days after the check."""
    moment = parse_ts(inspected_at, "inspected_at") + timedelta(days=HARNESS_INSPECTION_DAYS)
    return format_ts(moment)


def fall_factor_basis_points(fall_cm: int, rope_cm: int) -> int:
    """Fall factor in basis points: fall over rope out, capped at two."""
    if rope_cm < 1:
        raise ValidationError("rope_cm must be positive")
    if fall_cm < 0 or fall_cm > 2 * rope_cm:
        raise ValidationError("fall_cm must sit inside twice the rope out")
    return fall_cm * 10_000 // rope_cm


def belay_check_fresh(checked_at: str, starts_at: str) -> bool:
    """A belay check counts from 45 minutes before the booking starts."""
    checked = parse_ts(checked_at, "checked_at")
    starts = parse_ts(starts_at, "starts_at")
    return starts - timedelta(minutes=BELAY_FRESH_MINUTES) <= checked <= starts


def climbing_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at three days, three quarters at one."""
    tiers = ((72, 10_000), (24, 7_500), (4, 5_000))
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, tiers)


def _wall(store: Store, wall_id: int) -> Record:
    return store.get("climbing_walls", wall_id)


def _check_route(store: Store, values: Record) -> None:
    wall = _wall(store, int(values["wall_id"]))
    expected = route_retires_at(str(values["set_at"]))
    if str(values["retires_at"]) != expected:
        raise ValidationError(f"retires_at must be the computed {expected}")
    grade_rank(str(values["grade"]))
    minimum_holds = int(wall["height_cm"]) // 60
    if int(values["holds"]) < minimum_holds:
        raise ValidationError(
            f"a {wall['height_cm']} cm wall needs at least {minimum_holds} holds on a route"
        )
    if creating(values):
        twins = store.list_lower(
            "climbing_routes",
            "name",
            str(values["name"]),
            where={"wall_id": wall["id"], "status": ("open", "closed")},
        )
        if twins:
            raise ConflictError(f"route {values['name']!r} already stands on this wall")


def _overlapping_bookings(store: Store, wall_id: int, starts_at: str, ends_at: str) -> list[Record]:
    starts = parse_ts(starts_at)
    ends = parse_ts(ends_at)
    rows = store.list_compared(
        "climbing_bookings",
        "ends_at",
        ">",
        format_ts(starts),
        where={"wall_id": wall_id, "status": ("booked", "checked_in")},
        order="starts_at",
    )
    return [
        row
        for row in rows
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"])))
    ]


def _check_booking(store: Store, values: Record) -> None:
    wall = _wall(store, int(values["wall_id"]))
    fee = climbing_fee_cents(
        int(wall["block_cents"]),
        str(values["starts_at"]),
        str(values["ends_at"]),
        int(values["party_size"]),
        bool(int(values["peak"])),
    )
    if int(values["fee_cents"]) != fee:
        raise ValidationError(f"fee_cents must be the computed {fee}")
    if int(values["paid_cents"]) > fee:
        raise ValidationError("paid_cents must not pass the fee")
    if int(values["refunded_cents"]) > int(values["paid_cents"]):
        raise ValidationError("refunded_cents must not pass what was paid")
    if not creating(values):
        return
    if wall["status"] != "in_service":
        raise ConflictError(f"wall {wall['code']!r} is {wall['status']}")
    live = _overlapping_bookings(
        store, int(wall["id"]), str(values["starts_at"]), str(values["ends_at"])
    )
    held = sum(int(row["party_size"]) for row in live)
    capacity = wall_capacity(str(wall["kind"]), int(wall["lanes"]))
    if held + int(values["party_size"]) > capacity:
        raise ConflictError(f"wall holds {capacity} climbers then; {held} are already booked")
    for row in live:
        if str(row["climber_email"]).lower() == str(values["climber_email"]).lower():
            raise ConflictError(f"{values['climber_email']!r} already climbs then")


def _check_belay(store: Store, values: Record) -> None:
    store.get("climbing_bookings", int(values["booking_id"]))
    expected = 1 if int(values["harness_fit"]) and int(values["device_locked"]) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {expected} from fit and lock")


def _check_hire(store: Store, values: Record) -> None:
    harness = store.get("climbing_harnesses", int(values["harness_id"]))
    booking = store.get("climbing_bookings", int(values["booking_id"]))
    size = str(harness["size"])
    if int(values["fee_cents"]) != HARNESS_FEE_CENTS[size]:
        raise ValidationError(f"fee_cents must be the computed {HARNESS_FEE_CENTS[size]}")
    if int(values["deposit_cents"]) != HARNESS_DEPOSIT_CENTS[size]:
        raise ValidationError(f"deposit_cents must be the computed {HARNESS_DEPOSIT_CENTS[size]}")
    if values.get("returned_at") and parse_ts(str(values["returned_at"])) < parse_ts(
        str(values["hired_at"])
    ):
        raise ValidationError("a harness returns after it is hired, not before")
    if not creating(values):
        return
    if harness["status"] != "available":
        raise ConflictError(f"harness {harness['code']!r} is {harness['status']}")
    if parse_ts(str(values["hired_at"])) > parse_ts(harness_due_at(str(harness["inspected_at"]))):
        raise ConflictError(f"harness {harness['code']!r} inspection has lapsed")
    if booking["status"] not in ("booked", "checked_in"):
        raise ConflictError(f"booking is {booking['status']}")


def _check_ascent(store: Store, values: Record) -> None:
    route = store.get("climbing_routes", int(values["route_id"]))
    booking = store.get("climbing_bookings", int(values["booking_id"]))
    points = ascent_points(
        str(route["grade"]), bool(int(values["topped"])), int(values["attempts"])
    )
    if int(values["points"]) != points:
        raise ValidationError(f"points must be the computed {points}")
    if int(route["wall_id"]) != int(booking["wall_id"]):
        raise ValidationError("the route stands on another wall than the booking")
    climbed = parse_ts(str(values["climbed_at"]))
    if not parse_ts(str(booking["starts_at"])) <= climbed <= parse_ts(str(booking["ends_at"])):
        raise ValidationError("climbed_at sits inside the booking window")
    if creating(values) and route["status"] != "open":
        raise ConflictError(f"route {route['name']!r} is {route['status']}")


def _check_fall(store: Store, values: Record) -> None:
    route = store.get("climbing_routes", int(values["route_id"]))
    booking = store.get("climbing_bookings", int(values["booking_id"]))
    fall_factor_basis_points(int(values["fall_cm"]), int(values["rope_cm"]))
    if int(route["wall_id"]) != int(booking["wall_id"]):
        raise ValidationError("the fall route stands on another wall than the booking")
    fell = parse_ts(str(values["fell_at"]))
    if not parse_ts(str(booking["starts_at"])) <= fell <= parse_ts(str(booking["ends_at"])):
        raise ValidationError("fell_at sits inside the booking window")


# A booking checks in, completes, or ends before it starts; the
# lifecycle is named here so the spec below states it in one line.
BOOKING_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed",),
}

WALL_SPEC = spec(
    "climbing_walls",
    code=text(max_length=20),
    name=text(max_length=60),
    kind=text(choices=WALL_KINDS),
    height_cm=count(minimum=200, maximum=3_000),
    lanes=count(minimum=1, maximum=60),
    block_cents=money(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

ROUTE_SPEC = spec(
    "climbing_routes",
    wall_id=ref(),
    name=text(max_length=60),
    grade=text(choices=ROUTE_GRADES),
    setter_name=text(),
    set_at=stamp(),
    retires_at=stamp(),
    holds=count(minimum=1, maximum=400),
    status=status("open", ROUTE_STATUSES),
    transitions={"open": ("closed", "stripped"), "closed": ("open", "stripped")},
    validate=_check_route,
)

BOOKING_SPEC = spec(
    "climbing_bookings",
    wall_id=ref(),
    climber_name=text(),
    climber_email=email("climber_email"),
    starts_at=stamp(),
    ends_at=stamp(),
    party_size=count(minimum=1, maximum=60),
    peak=flag(),
    fee_cents=money(),
    paid_cents=money(default=0),
    refunded_cents=money(default=0),
    status=status("booked", BOOKING_STATUSES),
    transitions=BOOKING_TRANSITIONS,
    validate=_check_booking,
)

BELAY_SPEC = recorded_spec(
    "climbing_belay_checks",
    booking_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    knot=text(choices=BELAY_KNOTS),
    harness_fit=flag(),
    device_locked=flag(),
    passed=flag(),
    validate=_check_belay,
)

HARNESS_SPEC = spec(
    "climbing_harnesses",
    code=text(max_length=20),
    size=text(choices=HARNESS_SIZES),
    weight_grams=count(minimum=100, maximum=2_000),
    inspected_at=stamp(),
    status=status("available", HARNESS_STATUSES),
    unique=("code",),
    transitions={
        "available": ("hired", "maintenance", "retired"),
        "hired": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
)

HIRE_SPEC = spec(
    "climbing_harness_hires",
    harness_id=ref(),
    booking_id=ref(),
    hired_at=stamp(),
    returned_at=stamp(required=False),
    fee_cents=money(),
    deposit_cents=money(),
    status=status("hired", HIRE_STATUSES),
    transitions={"hired": ("returned", "lost")},
    validate=_check_hire,
)

ASCENT_SPEC = recorded_spec(
    "climbing_ascents",
    booking_id=ref(),
    route_id=ref(),
    climbed_at=stamp(),
    topped=flag(),
    attempts=count(minimum=1, maximum=50),
    points=count(minimum=0, maximum=10_000),
    validate=_check_ascent,
)

FALL_SPEC = recorded_spec(
    "climbing_falls",
    booking_id=ref(),
    route_id=ref(),
    fell_at=stamp(),
    fall_cm=count(minimum=0, maximum=2_000),
    rope_cm=count(minimum=1, maximum=6_000),
    injury=flag(),
    recorded_by=text(),
    validate=_check_fall,
)

SPECS = specs_of(
    WALL_SPEC, ROUTE_SPEC, BOOKING_SPEC, BELAY_SPEC, HARNESS_SPEC, HIRE_SPEC, ASCENT_SPEC, FALL_SPEC
)

__all__ = (
    "ASCENT_SPEC",
    "BELAY_FRESH_MINUTES",
    "BELAY_KNOTS",
    "BELAY_SPEC",
    "BLOCK_MINUTES",
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "BOOKING_TRANSITIONS",
    "FALL_REVIEW_CM",
    "FALL_SPEC",
    "HARNESS_DEPOSIT_CENTS",
    "HARNESS_FEE_CENTS",
    "HARNESS_INSPECTION_DAYS",
    "HARNESS_SIZES",
    "HARNESS_SPEC",
    "HARNESS_STATUSES",
    "HIRE_SPEC",
    "HIRE_STATUSES",
    "LANE_CAPACITY",
    "MAX_CLIMB_MINUTES",
    "PEAK_UPLIFT_BASIS_POINTS",
    "ROUTE_GRADES",
    "ROUTE_LIFE_DAYS",
    "ROUTE_SPEC",
    "ROUTE_STATUSES",
    "SPECS",
    "WALL_KINDS",
    "WALL_SPEC",
    "ascent_points",
    "basis_points",
    "belay_check_fresh",
    "climb_blocks",
    "climbing_fee_cents",
    "climbing_refund_cents",
    "fall_factor_basis_points",
    "grade_rank",
    "grams_from_kg",
    "harness_due_at",
    "route_retires_at",
    "wall_capacity",
)
