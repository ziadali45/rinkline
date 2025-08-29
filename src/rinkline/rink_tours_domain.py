"""Domain layer for rink_tours: constants, pure rules, validators, specs.

Split from ``rink_tours_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``rink_tours_services`` re-exports
these names for existing callers, and ``rink_tours`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

# route -> (capacity, min_age, adult_cents, child_cents, minutes)
ROUTES: dict[str, tuple[int, int, int, int, int]] = {
    "concourse": (40, 0, 900, 500, 45),
    "dressing_rooms": (24, 5, 1_200, 700, 60),
    "plant_room": (12, 12, 1_800, 1_000, 75),
    "ice_level": (20, 8, 1_500, 900, 60),
}
VISITORS_PER_GUIDE = 12
GROUP_DISCOUNT_VISITORS = 20
GROUP_DISCOUNT_BASIS_POINTS = 1_000
TOUR_STATUSES = ("scheduled", "confirmed", "completed", "cancelled")
BOOKING_STATUSES = ("booked", "checked_in", "cancelled", "no_show")


def route_terms(route: str) -> tuple[int, int, int, int, int]:
    """Capacity, minimum age, prices, and minutes for a route."""
    try:
        return ROUTES[route]
    except KeyError:
        raise ValidationError(f"unknown route {route!r}") from None


def guides_needed(visitors: int) -> int:
    """Guides for a group at twelve visitors a guide, rounded up."""
    if visitors < 1:
        raise ValidationError("visitors must be positive")
    return (visitors + VISITORS_PER_GUIDE - 1) // VISITORS_PER_GUIDE


def tour_price_cents(route: str, adults: int, children: int) -> int:
    """Exact ticket money with the group discount in basis points."""
    _capacity, _age, adult_cents, child_cents, _minutes = route_terms(route)
    if adults < 0 or children < 0 or adults + children < 1:
        raise ValidationError("a booking needs at least one visitor")
    gross = adults * adult_cents + children * child_cents
    if adults + children >= GROUP_DISCOUNT_VISITORS:
        return gross - gross * GROUP_DISCOUNT_BASIS_POINTS // 10_000
    return gross


def refund_cents(price_cents: int, starts_at: str, cancelled_at: str, by_rink: bool) -> int:
    """Refund ladder by notice; rink cancellations refund in full."""
    if price_cents < 0:
        raise ValidationError("price_cents must not be negative")
    if by_rink:
        return price_cents
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=7):
        return price_cents
    if notice >= timedelta(days=2):
        return price_cents // 2
    return 0


def _booked_visitors(store: Store, tour_id: int) -> int:
    return sum(
        int(row["adults"]) + int(row["children"])
        for row in store.list("tour_bookings", where={"tour_id": tour_id})
        if row["status"] in ("booked", "checked_in")
    )


def _check_tour(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "tour")
    _capacity, _age, _adult, _child, minutes = route_terms(str(values["route"]))
    if minutes_between(starts, ends) != minutes:
        raise ValidationError(
            f"a {values['route']} tour runs {minutes} minutes, "
            f"not {minutes_between(starts, ends):g}"
        )
    if not creating(values):
        return
    for other in store.list("rink_tours", where={"guide_name": values["guide_name"]}):
        if other["status"] in ("cancelled", "completed"):
            continue
        clash = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if clash:
            raise ConflictError(
                f"guide {values['guide_name']!r} already leads tour #{other['id']} then"
            )


def _check_booking(store: Store, values: Record) -> None:
    if not creating(values):
        return
    tour = store.get_in("rink_tours", int(values["tour_id"]), ("scheduled", "confirmed"), "tour")
    capacity, min_age, _adult, _child, _minutes = route_terms(str(tour["route"]))
    visitors = int(values["adults"]) + int(values["children"])
    already = _booked_visitors(store, int(values["tour_id"]))
    if already + visitors > capacity:
        raise ConflictError(
            f"booking would reach {already + visitors} visitors, over the "
            f"{tour['route']} cap {capacity}"
        )
    if int(values["youngest_age"]) < min_age:
        raise ValidationError(
            f"the {tour['route']} route takes visitors aged {min_age} and over; "
            f"youngest here is {values['youngest_age']}"
        )
    expected = tour_price_cents(str(tour["route"]), int(values["adults"]), int(values["children"]))
    if int(values["price_cents"]) != expected:
        raise ValidationError(f"price_cents must be the computed {expected}")
    if parse_ts(str(values["booked_at"])) >= parse_ts(str(tour["starts_at"])):
        raise ValidationError("a booking cannot be made after the tour starts")


def _check_briefing(store: Store, values: Record) -> None:
    if not creating(values):
        return
    tour = store.get("rink_tours", int(values["tour_id"]))
    if parse_ts(str(values["briefed_at"])) > parse_ts(str(tour["starts_at"])):
        raise ValidationError("the safety briefing must finish before the tour starts")


TOUR_SPEC = spec(
    "rink_tours",
    route=text(choices=tuple(ROUTES)),
    guide_name=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    guides_assigned=count(minimum=1, maximum=10, default=1),
    cancel_reason=text(max_length=200, required=False, default=""),
    status=status("scheduled", TOUR_STATUSES),
    transitions={
        "scheduled": ("confirmed", "cancelled"),
        "confirmed": ("completed", "cancelled"),
    },
    validate=_check_tour,
)

BOOKING_SPEC = spec(
    "tour_bookings",
    tour_id=ref(),
    booker_name=text(max_length=80),
    booker_email=email(),
    adults=count(maximum=40),
    children=count(maximum=40),
    youngest_age=count(maximum=120),
    price_cents=money(),
    refunded_cents=money(default=0),
    booked_at=stamp(),
    status=status("booked", BOOKING_STATUSES),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_booking,
)

BRIEFING_SPEC = recorded_spec(
    "tour_briefings",
    tour_id=ref(),
    briefed_at=stamp(),
    briefer_name=text(max_length=80),
    visitors_briefed=count(minimum=1, maximum=40),
    validate=_check_briefing,
)

GUIDE_SPEC = recorded_spec(
    "tour_guide_hours",
    tour_id=ref(),
    guide_name=text(max_length=80),
    minutes=count(minimum=1, maximum=600),
    pay_cents=money(),
)

SPECS = specs_of(TOUR_SPEC, BOOKING_SPEC, BRIEFING_SPEC, GUIDE_SPEC)
