"""Snowshoe club: graded routes, led outings, and kit deposits.

Rules unique to this slice:
- A route grade sets the leader ratio, the snow depth that
  opens it, and the wind that calls it off; an outing planned
  outside those bounds is refused in the writing transaction,
  and a thin condition report rests the route at once.
- Fees are exact cents by member kind plus a grade surcharge
  in basis points, deposits are held per booking, and a
  cancellation refund follows the notice ladder — none of the
  three is ever typed onto the booking by hand.
- Capacity is counted in SQL inside the booking transaction,
  and an outing completes only when every booking is checked
  in, cancelled, or marked a no-show by name.
- Leader, member, and reporter names make the registers
  manager-only; planning, booking, and condition reports are
  operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.snowshoe_club_domain import (
    BOOKING_SPEC,
    CONDITION_SPEC,
    CRUST_KINDS,
    GRADES,
    MEMBER_KINDS,
    OUTING_SPEC,
    ROUTE_SPEC,
    SPECS,
    boot_fits,
    condition_verdict,
    deck_length_cm,
    deposit_cents,
    estimated_minutes,
    fee_cents,
    leaders_required,
    quote_snowshoe,
    refund_cents,
    turnaround_minutes,
)
from rinkline.snowshoe_club_services import (
    add_route,
    book_place,
    cancel_booking,
    cancel_outing,
    complete_outing,
    plan_outing,
    report_conditions,
    route_position,
    snowshoe_summary,
)

__all__ = [
    "BOOKING_SPEC",
    "COMMANDS",
    "CONDITION_SPEC",
    "CRUST_KINDS",
    "GRADES",
    "MEMBER_KINDS",
    "OUTING_SPEC",
    "ROUTE_SPEC",
    "SPECS",
    "add_route",
    "book_place",
    "boot_fits",
    "cancel_booking",
    "cancel_outing",
    "complete_outing",
    "condition_verdict",
    "deck_length_cm",
    "deposit_cents",
    "estimated_minutes",
    "fee_cents",
    "leaders_required",
    "plan_outing",
    "quote_snowshoe",
    "refund_cents",
    "report_conditions",
    "route_position",
    "snowshoe_summary",
    "turnaround_minutes",
]

catalogue = commands.catalogue_of(grades=GRADES, member_kinds=MEMBER_KINDS, crusts=CRUST_KINDS)
list_routes = commands.lister("snowshoe_routes", order="code", filters=("grade", "status"))
list_outings = commands.lister("snowshoe_outings", filters=("status",), int_filters=("route_id",))
list_bookings = commands.lister(
    "snowshoe_bookings", filters=("member_kind", "status"), int_filters=("outing_id",)
)
route_add = commands.delegate(
    add_route, "code", "name", "grade", "distance_m:int", "ascent_m:int", "max_party:int"
)
route_rest = commands.transitioner("snowshoe_routes", "resting")
route_reopen = commands.transitioner("snowshoe_routes", "open")
route_close = commands.transitioner("snowshoe_routes", "closed")
outing_plan = commands.delegate(
    plan_outing,
    "route_id:int",
    "leader_name",
    "starts_at",
    "places:int",
    "leaders:int",
    "snow_depth_mm:int",
    "wind_kmh:int",
)
outing_cancel = commands.delegate(cancel_outing, "id:int", "cancelled_at")
outing_complete = commands.delegate(complete_outing, "id:int", "completed_at")
book = commands.delegate(
    book_place, "outing_id:int", "member_name", "member_kind", "boot_cm:int", "booked_at"
)
booking_checkin = commands.transitioner("snowshoe_bookings", "checked_in")
booking_noshow = commands.transitioner("snowshoe_bookings", "no_show")
booking_cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at")
conditions = commands.delegate(
    report_conditions,
    "route_id:int",
    "reported_at",
    "snow_depth_mm:int",
    "crust",
    "reporter_name",
)
position = commands.delegate(route_position, "id:int")
quote = commands.calculator(quote_snowshoe, "grade", "members:int", "guests:int", "juniors:int")
summary = commands.delegate(snowshoe_summary, "window")

COMMANDS = commands.registry(
    "snowshoe",
    ("catalogue", "Route grades, member kinds, and crust kinds.", catalogue),
    ("quote", "Exact party fee and deposits for a grade.", quote),
    ("routes", "Routes with grades and party caps (manager).", list_routes),
    ("outings", "Outings with leader names (manager).", list_outings),
    ("bookings", "Bookings with member names (manager).", list_bookings),
    ("route-add", "Open a snowshoe route (manager).", route_add),
    ("route-rest", "Rest a route (manager).", route_rest),
    ("route-reopen", "Reopen a rested route (manager).", route_reopen),
    ("route-close", "Close a route for the season (manager).", route_close),
    ("position", "Route standing and deposits held (manager).", position),
    ("summary", "Snowshoe summary (manager).", summary),
    ("outing-plan", "Plan a led outing.", outing_plan),
    ("outing-cancel", "Cancel a planned outing.", outing_cancel),
    ("outing-complete", "Complete an outing, bookings resolved.", outing_complete),
    ("book", "Book a place on an outing.", book),
    ("booking-checkin", "Check a walker in.", booking_checkin),
    ("booking-noshow", "Mark a booking a no-show.", booking_noshow),
    ("booking-cancel", "Cancel a booking for a ladder refund.", booking_cancel),
    ("conditions", "Report snow conditions on a route.", conditions),
)
