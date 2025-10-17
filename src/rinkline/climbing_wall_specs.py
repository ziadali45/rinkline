"""Table specs for the climbing wall.

Split from ``climbing_wall_domain`` so the declarative table
shapes read separately from the grade/fee rules and the
validators they reference; ``climbing_wall_services``
re-exports these names for existing callers.
"""

from __future__ import annotations

from rinkline.climbing_wall_domain import (
    BELAY_KNOTS,
    BOOKING_STATUSES,
    HARNESS_SIZES,
    HARNESS_STATUSES,
    HIRE_STATUSES,
    ROUTE_GRADES,
    ROUTE_STATUSES,
    WALL_KINDS,
    _check_ascent,
    _check_belay,
    _check_booking,
    _check_fall,
    _check_hire,
    _check_route,
)
from rinkline.store import count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, recorded_spec, specs_of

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
