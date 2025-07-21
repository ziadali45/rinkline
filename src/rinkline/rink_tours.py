"""Behind-the-scenes rink tours: guides, plant room, group caps.

Rules unique to this slice:
- A tour is capped by its route: the plant room takes fewer
  visitors than the concourse, and a booking that passes the
  route cap is refused inside the transaction, however keen
  the school secretary sounds on the phone.
- One guide shepherds at most twelve visitors, so the guides
  needed are computed from the group size and a tour cannot
  be confirmed short-staffed; the same guide cannot lead two
  overlapping tours.
- The plant room is an ammonia area: every visitor on that
  route needs a recorded safety briefing before the tour
  starts, and children under the route minimum age are
  refused at booking, not at the plant room door.
- Ticket money is exact: adult and child prices from the
  route, a group discount in basis points at twenty visitors,
  and a refund ladder by notice given — full at a week, half
  at two days, nothing inside two days.
- A tour cancelled by the rink refunds in full whatever the
  notice, because the visitors did not choose the ammonia
  alarm, and the cancellation reason is recorded.
- Visitor names and refund money are sensitive: tours,
  bookings, positions, and the summary need a manager.
  Checking visitors in is operator work; the catalogue and
  the price quote are viewer-safe and name nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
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


def book_tour(
    store: Store,
    tour_id: int,
    booker_name: str,
    booker_email: str,
    adults: int,
    children: int,
    youngest_age: int,
    booked_at: str,
) -> Record:
    """Book visitors onto a tour; price and cap are computed."""
    tour = store.get("rink_tours", tour_id)
    row = store.add(
        "tour_bookings",
        tour_id=tour_id,
        booker_name=booker_name,
        booker_email=booker_email,
        adults=adults,
        children=children,
        youngest_age=youngest_age,
        price_cents=tour_price_cents(str(tour["route"]), adults, children),
        booked_at=booked_at,
    )
    capacity = route_terms(str(tour["route"]))[0]
    row["visitors_booked"] = _booked_visitors(store, tour_id)
    row["places_left"] = capacity - int(row["visitors_booked"])
    return row


def confirm_tour(store: Store, tour_id: int) -> Record:
    """Confirm only with enough guides and any briefing done."""
    tour = store.get_in("rink_tours", tour_id, ("scheduled",), "tour")
    visitors = _booked_visitors(store, tour_id)
    if visitors < 1:
        raise ConflictError("a tour with no visitors is a walk, not a tour")
    needed = guides_needed(visitors)
    if int(tour["guides_assigned"]) < needed:
        raise ConflictError(
            f"{visitors} visitors need {needed} guides; {tour['guides_assigned']} assigned"
        )
    if tour["route"] == "plant_room":
        briefings = store.list("tour_briefings", where={"tour_id": tour_id, "status": "recorded"})
        briefed = commands.total_cents(briefings, "visitors_briefed")
        if briefed < visitors:
            raise ConflictError(
                f"plant room tour needs every visitor briefed; {briefed} of {visitors} briefed"
            )
    row = store.transition("rink_tours", tour_id, "confirmed")
    row["visitors"] = visitors
    row["guides_needed"] = needed
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str, by_rink: bool) -> Record:
    """Cancel a booking on the refund ladder, exact cents."""
    booking = store.get_in("tour_bookings", booking_id, ("booked",), "booking")
    tour = store.get("rink_tours", int(booking["tour_id"]))
    refund = refund_cents(
        int(booking["price_cents"]), str(tour["starts_at"]), cancelled_at, by_rink
    )
    row = store.transition("tour_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["price_cents"]) - refund
    return row


def cancel_tour(store: Store, tour_id: int, cancelled_at: str, reason: str) -> Record:
    """Rink cancellation: every live booking refunds in full."""
    if len(reason.strip()) < 10:
        raise ValidationError("a rink cancellation needs a recorded reason")
    tour = store.get_in("rink_tours", tour_id, ("scheduled", "confirmed"), "tour")
    refunded = 0
    with store.transaction():
        for booking in store.list("tour_bookings", where={"tour_id": tour_id}):
            if booking["status"] != "booked":
                continue
            amount = refund_cents(
                int(booking["price_cents"]), str(tour["starts_at"]), cancelled_at, True
            )
            store.transition(
                "tour_bookings", int(booking["id"]), "cancelled", {"refunded_cents": amount}
            )
            refunded += amount
        row = store.transition("rink_tours", tour_id, "cancelled", {"cancel_reason": reason})
    row["refunded_cents"] = refunded
    return row


def record_guide_hours(
    store: Store, tour_id: int, guide_name: str, minutes: int, hourly_rate_cents: int
) -> Record:
    """Guide pay from exact minutes at the hourly rate."""
    if hourly_rate_cents < 1:
        raise ValidationError("hourly_rate_cents must be positive")
    tour = store.get_in("rink_tours", tour_id, ("confirmed", "completed"), "tour")
    pay = (hourly_rate_cents * minutes + 59) // 60
    row = store.add(
        "tour_guide_hours",
        tour_id=tour_id,
        guide_name=guide_name,
        minutes=minutes,
        pay_cents=pay,
    )
    row["route"] = tour["route"]
    return row


def tour_position(store: Store, tour_id: int) -> Record:
    """Visitors, money, briefings, and guide pay for one tour."""
    tour = store.get("rink_tours", tour_id)
    bookings = store.list("tour_bookings", where={"tour_id": tour_id})
    live = [row for row in bookings if row["status"] in ("booked", "checked_in")]
    briefings = store.list("tour_briefings", where={"tour_id": tour_id, "status": "recorded"})
    hours = store.list("tour_guide_hours", where={"tour_id": tour_id, "status": "recorded"})
    capacity = route_terms(str(tour["route"]))[0]
    visitors = _booked_visitors(store, tour_id)
    return {
        "tour_id": tour_id,
        "route": tour["route"],
        "status": tour["status"],
        "capacity": capacity,
        "visitors": visitors,
        "places_left": capacity - visitors,
        "guides_needed": guides_needed(visitors) if visitors else 0,
        "guides_assigned": tour["guides_assigned"],
        "takings_cents": commands.total_cents(live, "price_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "visitors_briefed": commands.total_cents(briefings, "visitors_briefed"),
        "guide_pay_cents": commands.total_cents(hours, "pay_cents"),
    }


def tour_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tours, visitors, and refund money over a window."""
    tours = store.between("rink_tours", "starts_at", start, end)
    bookings = store.between("tour_bookings", "booked_at", start, end)
    live = [row for row in bookings if row["status"] in ("booked", "checked_in")]
    return {
        "tours": len(tours),
        "tours_by_status": commands.counts_by(tours, "status", TOUR_STATUSES),
        "tours_by_route": commands.counts_by(tours, "route", tuple(ROUTES)),
        "bookings": len(bookings),
        "visitors": sum(int(row["adults"]) + int(row["children"]) for row in live),
        "takings_cents": commands.total_cents(live, "price_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
    }


def quote_tour(route: str, adults: int, children: int) -> Record:
    """Price, capacity, and guides for a group (viewer)."""
    capacity, min_age, _adult, _child, minutes = route_terms(route)
    return {
        "route": route,
        "capacity": capacity,
        "min_age": min_age,
        "minutes": minutes,
        "visitors": adults + children,
        "guides_needed": guides_needed(adults + children),
        "price_cents": tour_price_cents(route, adults, children),
    }


def guide_schedule(store: Store, guide_name: str, start: datetime, end: datetime) -> list[Record]:
    """One guide's tours in a window with visitors and takings.

    Rostering from the tour rows alone hides the load; visitors
    per tour and the route say whether the guide is shepherding
    twelve people through ammonia or forty round the concourse.
    """
    rows: list[Record] = []
    tours = store.between("rink_tours", "starts_at", start, end)
    for tour in tours:
        if str(tour["guide_name"]).lower() != guide_name.lower():
            continue
        if tour["status"] == "cancelled":
            continue
        bookings = [
            row
            for row in store.list("tour_bookings", where={"tour_id": tour["id"]})
            if row["status"] in ("booked", "checked_in")
        ]
        rows.append(
            {
                "tour_id": tour["id"],
                "route": tour["route"],
                "starts_at": tour["starts_at"],
                "status": tour["status"],
                "visitors": sum(int(row["adults"]) + int(row["children"]) for row in bookings),
                "takings_cents": commands.total_cents(bookings, "price_cents"),
            }
        )
    return rows


def route_position(store: Store, route: str, start: datetime, end: datetime) -> Record:
    """One route's tours, visitors, takings, and refunds.

    Whether the plant room tour earns its briefing time is a
    per-route question; cancellations and refunds sit beside
    takings so a popular but fragile route shows both faces.
    """
    route_terms(route)
    tours = [
        row for row in store.between("rink_tours", "starts_at", start, end) if row["route"] == route
    ]
    tour_ids = {int(row["id"]) for row in tours}
    bookings = [row for row in store.list("tour_bookings") if int(row["tour_id"]) in tour_ids]
    live = [row for row in bookings if row["status"] in ("booked", "checked_in")]
    return {
        "route": route,
        "tours": len(tours),
        "tours_cancelled": commands.count_where(tours, "status", "cancelled"),
        "visitors": sum(int(row["adults"]) + int(row["children"]) for row in live),
        "takings_cents": commands.total_cents(live, "price_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "capacity_per_tour": route_terms(route)[0],
    }


catalogue = commands.catalogue_of(
    routes=tuple(ROUTES),
    visitors_per_guide=VISITORS_PER_GUIDE,
    group_discount_visitors=GROUP_DISCOUNT_VISITORS,
)
quote = commands.calculator(quote_tour, "route", "adults:int", "children:int=0")
list_tours = commands.lister("rink_tours", order="starts_at", filters=("route", "status"))
add_tour = commands.creator(
    "rink_tours", ("route", "guide_name", "starts_at", "ends_at", "guides_assigned")
)
book = commands.delegate(
    book_tour,
    "tour_id:int",
    "booker_name",
    "booker_email",
    "adults:int",
    "children:int",
    "youngest_age:int",
    "booked_at:datestr",
)
list_bookings = commands.lister(
    "tour_bookings", order="booked_at", filters=("status",), int_filters=("tour_id",)
)
check_in = commands.transitioner("tour_bookings", "checked_in")
confirm = commands.delegate(confirm_tour, "id:int")
complete = commands.transitioner("rink_tours", "completed")
booking_cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at:datestr", "by_rink:flag")
tour_cancel = commands.delegate(cancel_tour, "id:int", "cancelled_at:datestr", "reason")
briefing = commands.creator(
    "tour_briefings", ("tour_id", "briefed_at", "briefer_name", "visitors_briefed")
)
guide_hours = commands.delegate(
    record_guide_hours, "tour_id:int", "guide_name", "minutes:int", "hourly_rate_cents:int"
)
guide_schedule_cmd = commands.delegate(guide_schedule, "guide_name", "window")
position = commands.delegate(tour_position, "tour_id:int")
route_position_cmd = commands.delegate(route_position, "route", "window")
summary = commands.delegate(tour_summary, "window")

COMMANDS = commands.registry(
    "tours",
    ("catalogue", "Routes, guide ratio, group discount.", catalogue),
    ("quote", "Price and guides by route and group.", quote),
    ("tours", "Tour register (manager).", list_tours),
    ("tour-add", "Schedule a tour (manager).", add_tour),
    ("book", "Book visitors onto a tour (manager).", book),
    ("bookings", "Booking register (manager).", list_bookings),
    ("check-in", "Check a booking in.", check_in),
    ("confirm", "Confirm guides and briefing (manager).", confirm),
    ("complete", "Complete a confirmed tour.", complete),
    ("booking-cancel", "Cancel on the refund ladder (manager).", booking_cancel),
    ("tour-cancel", "Rink-cancel with full refunds (manager).", tour_cancel),
    ("briefing", "Record a safety briefing.", briefing),
    ("guide-hours", "Record guide pay minutes (manager).", guide_hours),
    ("guide-schedule", "One guide's tours in a window (manager).", guide_schedule_cmd),
    ("position", "One tour's visitors and money (manager).", position),
    ("route-position", "One route's tours and takings (manager).", route_position_cmd),
    ("summary", "Tour summary over a window (manager).", summary),
)
