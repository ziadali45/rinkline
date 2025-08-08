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

from rinkline import commands
from rinkline.rink_tours_services import (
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
    book_tour,
    cancel_booking,
    cancel_tour,
    confirm_tour,
    guide_schedule,
    guides_needed,
    quote_tour,
    record_guide_hours,
    refund_cents,
    route_position,
    route_terms,
    tour_position,
    tour_price_cents,
    tour_summary,
)

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "BRIEFING_SPEC",
    "COMMANDS",
    "GROUP_DISCOUNT_BASIS_POINTS",
    "GROUP_DISCOUNT_VISITORS",
    "GUIDE_SPEC",
    "ROUTES",
    "SPECS",
    "TOUR_SPEC",
    "TOUR_STATUSES",
    "VISITORS_PER_GUIDE",
    "add_tour",
    "book",
    "book_tour",
    "booking_cancel",
    "briefing",
    "cancel_booking",
    "cancel_tour",
    "catalogue",
    "check_in",
    "complete",
    "confirm",
    "confirm_tour",
    "guide_hours",
    "guide_schedule",
    "guide_schedule_cmd",
    "guides_needed",
    "list_bookings",
    "list_tours",
    "position",
    "quote",
    "quote_tour",
    "record_guide_hours",
    "refund_cents",
    "route_position",
    "route_position_cmd",
    "route_terms",
    "summary",
    "tour_cancel",
    "tour_position",
    "tour_price_cents",
    "tour_summary",
)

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
