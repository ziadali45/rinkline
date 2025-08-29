"""Service layer for rink_tours: transactional domain logic.

Constants, pure rules, validators, and specs live in
``rink_tours_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here. Tour bookings, confirmations, and guide hours run here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.rink_tours_domain import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    BRIEFING_SPEC,
    GROUP_DISCOUNT_BASIS_POINTS,
    GROUP_DISCOUNT_VISITORS,
    GUIDE_SPEC,
    ROUTES,
    SPECS,
    TOUR_SPEC,
    TOUR_STATUSES,
    VISITORS_PER_GUIDE,
    _booked_visitors,
    guides_needed,
    refund_cents,
    route_terms,
    tour_price_cents,
)
from rinkline.store import Record, Store

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "BRIEFING_SPEC",
    "GROUP_DISCOUNT_BASIS_POINTS",
    "GROUP_DISCOUNT_VISITORS",
    "GUIDE_SPEC",
    "ROUTES",
    "SPECS",
    "TOUR_SPEC",
    "TOUR_STATUSES",
    "VISITORS_PER_GUIDE",
    "book_tour",
    "cancel_booking",
    "cancel_tour",
    "confirm_tour",
    "guide_schedule",
    "guides_needed",
    "quote_tour",
    "record_guide_hours",
    "refund_cents",
    "route_position",
    "route_terms",
    "tour_position",
    "tour_price_cents",
    "tour_summary",
)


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
