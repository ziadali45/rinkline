"""Climbing wall: routes, bookings, belay checks, harness hire, falls.

Rules unique to this slice:
- Capacity is per lane by wall kind: a boulder lane crowds, a
  roped lane pairs climber and belayer, an auto-belay is solo;
  overlapping parties are summed live in the booking transaction.
- Fees run per climber per started half-hour block with a peak
  uplift of a quarter, and the refund ladder steps at three days,
  one day, and four hours of notice, in exact cents.
- A route retires ninety days after setting, its name stands once
  per wall, and an injury or a three-metre fall closes it in the
  same transaction that records the fall.
- Roped check-in demands a fresh passed belay check; harness hire
  money is pinned by size and a lapsed inspection refuses hire.
- Climber names and money are sensitive: registers, positions,
  and the summary need a manager. Belay checks, check-in, harness
  returns, and fall records are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.climbing_wall_services import ASCENT_SPEC as ASCENT_SPEC
from rinkline.climbing_wall_services import BELAY_FRESH_MINUTES as BELAY_FRESH_MINUTES
from rinkline.climbing_wall_services import BELAY_KNOTS as BELAY_KNOTS
from rinkline.climbing_wall_services import BELAY_SPEC as BELAY_SPEC
from rinkline.climbing_wall_services import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.climbing_wall_services import BOOKING_SPEC as BOOKING_SPEC
from rinkline.climbing_wall_services import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.climbing_wall_services import FALL_REVIEW_CM as FALL_REVIEW_CM
from rinkline.climbing_wall_services import FALL_SPEC as FALL_SPEC
from rinkline.climbing_wall_services import HARNESS_DEPOSIT_CENTS as HARNESS_DEPOSIT_CENTS
from rinkline.climbing_wall_services import HARNESS_FEE_CENTS as HARNESS_FEE_CENTS
from rinkline.climbing_wall_services import HARNESS_INSPECTION_DAYS as HARNESS_INSPECTION_DAYS
from rinkline.climbing_wall_services import HARNESS_SIZES as HARNESS_SIZES
from rinkline.climbing_wall_services import HARNESS_SPEC as HARNESS_SPEC
from rinkline.climbing_wall_services import HARNESS_STATUSES as HARNESS_STATUSES
from rinkline.climbing_wall_services import HIRE_SPEC as HIRE_SPEC
from rinkline.climbing_wall_services import HIRE_STATUSES as HIRE_STATUSES
from rinkline.climbing_wall_services import LANE_CAPACITY as LANE_CAPACITY
from rinkline.climbing_wall_services import MAX_CLIMB_MINUTES as MAX_CLIMB_MINUTES
from rinkline.climbing_wall_services import PEAK_UPLIFT_BASIS_POINTS as PEAK_UPLIFT_BASIS_POINTS
from rinkline.climbing_wall_services import ROUTE_GRADES as ROUTE_GRADES
from rinkline.climbing_wall_services import ROUTE_LIFE_DAYS as ROUTE_LIFE_DAYS
from rinkline.climbing_wall_services import ROUTE_SPEC as ROUTE_SPEC
from rinkline.climbing_wall_services import ROUTE_STATUSES as ROUTE_STATUSES
from rinkline.climbing_wall_services import SPECS as SPECS
from rinkline.climbing_wall_services import WALL_KINDS as WALL_KINDS
from rinkline.climbing_wall_services import WALL_SPEC as WALL_SPEC
from rinkline.climbing_wall_services import ascent_points as ascent_points
from rinkline.climbing_wall_services import basis_points as basis_points
from rinkline.climbing_wall_services import belay_check_fresh as belay_check_fresh
from rinkline.climbing_wall_services import book_climbing as book_climbing
from rinkline.climbing_wall_services import cancel_climbing_booking as cancel_climbing_booking
from rinkline.climbing_wall_services import check_in_climber as check_in_climber
from rinkline.climbing_wall_services import climb_blocks as climb_blocks
from rinkline.climbing_wall_services import climbing_fee_cents as climbing_fee_cents
from rinkline.climbing_wall_services import climbing_refund_cents as climbing_refund_cents
from rinkline.climbing_wall_services import climbing_summary as climbing_summary
from rinkline.climbing_wall_services import fall_factor_basis_points as fall_factor_basis_points
from rinkline.climbing_wall_services import grade_rank as grade_rank
from rinkline.climbing_wall_services import grams_from_kg as grams_from_kg
from rinkline.climbing_wall_services import harness_due_at as harness_due_at
from rinkline.climbing_wall_services import hire_harness as hire_harness
from rinkline.climbing_wall_services import quote_climbing as quote_climbing
from rinkline.climbing_wall_services import record_ascent as record_ascent
from rinkline.climbing_wall_services import record_belay_check as record_belay_check
from rinkline.climbing_wall_services import record_fall as record_fall
from rinkline.climbing_wall_services import return_harness as return_harness
from rinkline.climbing_wall_services import route_retires_at as route_retires_at
from rinkline.climbing_wall_services import routes_due as routes_due
from rinkline.climbing_wall_services import wall_capacity as wall_capacity
from rinkline.climbing_wall_services import wall_position as wall_position

# -- CLI layer -------------------------------------------------------
climbing_catalogue = commands.catalogue_of(
    wall_kinds=WALL_KINDS,
    route_grades=ROUTE_GRADES,
    block_minutes=BLOCK_MINUTES,
    route_life_days=ROUTE_LIFE_DAYS,
    belay_knots=BELAY_KNOTS,
    harness_sizes=HARNESS_SIZES,
)
climbing_quote = commands.calculator(
    quote_climbing,
    "block_cents:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "party_size:int",
    "peak:flag",
    "kind",
    "lanes:int",
)
climbing_walls = commands.lister("climbing_walls", order="code", filters=("kind", "status"))
climbing_wall_add = commands.creator(
    "climbing_walls", ("code", "name", "kind", "height_cm", "lanes", "block_cents")
)
climbing_routes = commands.lister(
    "climbing_routes", order="retires_at", filters=("grade", "status"), int_filters=("wall_id",)
)
climbing_route_add = commands.creator(
    "climbing_routes",
    ("wall_id", "name", "grade", "setter_name", "set_at", "retires_at", "holds"),
)
climbing_route_close = commands.transitioner("climbing_routes", "closed")
climbing_route_strip = commands.transitioner("climbing_routes", "stripped")
climbing_book = commands.delegate(
    book_climbing,
    "wall_id:int",
    "climber_name",
    "climber_email",
    "starts_at:datestr",
    "ends_at:datestr",
    "party_size:int",
    "peak:flag",
)
climbing_bookings = commands.lister(
    "climbing_bookings", order="starts_at", filters=("status",), int_filters=("wall_id",)
)
climbing_cancel = commands.delegate(cancel_climbing_booking, "id:int", "cancelled_at:datestr")
climbing_belay = commands.delegate(
    record_belay_check,
    "booking_id:int",
    "checked_at:datestr",
    "@actor",
    "knot",
    "harness_fit:flag",
    "device_locked:flag",
)
climbing_check_in = commands.delegate(check_in_climber, "id:int", "at:datestr")
climbing_harnesses = commands.lister("climbing_harnesses", order="code", filters=("size", "status"))
climbing_harness_add = commands.creator(
    "climbing_harnesses", ("code", "size", "weight_grams", "inspected_at")
)
climbing_harness_hire = commands.delegate(
    hire_harness, "harness_id:int", "booking_id:int", "hired_at:datestr"
)
climbing_hires = commands.lister(
    "climbing_harness_hires", order="hired_at", filters=("status",), int_filters=("booking_id",)
)
climbing_harness_return = commands.delegate(
    return_harness, "id:int", "returned_at:datestr", "damaged:flag"
)
climbing_ascents = commands.lister(
    "climbing_ascents", order="climbed_at", filters=("status",), int_filters=("booking_id",)
)
climbing_ascent_record = commands.delegate(
    record_ascent,
    "booking_id:int",
    "route_id:int",
    "climbed_at:datestr",
    "topped:flag",
    "attempts:int",
)
climbing_fall = commands.delegate(
    record_fall,
    "booking_id:int",
    "route_id:int",
    "fell_at:datestr",
    "fall_cm:int",
    "rope_cm:int",
    "injury:flag",
    "@actor",
)
climbing_falls = commands.lister(
    "climbing_falls", order="fell_at", filters=("status",), int_filters=("route_id",)
)
climbing_routes_due = commands.delegate(routes_due, "at:date", "within_days:int=30")
climbing_position = commands.delegate(wall_position, "wall_id:int")
climbing_summary_cmd = commands.delegate(climbing_summary, "window")

COMMANDS = commands.registry(
    "climbing",
    ("catalogue", "Wall kinds, grades, and block minutes.", climbing_catalogue),
    ("quote", "Fee, blocks, and capacity for a party.", climbing_quote),
    ("walls", "Wall register (manager).", climbing_walls),
    ("wall-add", "Add a climbing wall (manager).", climbing_wall_add),
    ("routes", "Route register (manager).", climbing_routes),
    ("route-add", "Set a route (manager).", climbing_route_add),
    ("route-close", "Close a route for review.", climbing_route_close),
    ("route-strip", "Strip a retired route (manager).", climbing_route_strip),
    ("book", "Book a climbing party (manager).", climbing_book),
    ("bookings", "Booking register (manager).", climbing_bookings),
    ("booking-cancel", "Cancel on the refund ladder (manager).", climbing_cancel),
    ("belay-check", "Record a belay check.", climbing_belay),
    ("check-in", "Check a party in.", climbing_check_in),
    ("harnesses", "Harness register (manager).", climbing_harnesses),
    ("harness-add", "Add a harness (manager).", climbing_harness_add),
    ("harness-hire", "Hire a harness out (manager).", climbing_harness_hire),
    ("hires", "Harness hire register (manager).", climbing_hires),
    ("harness-return", "Take a harness back.", climbing_harness_return),
    ("ascents", "Ascent register (manager).", climbing_ascents),
    ("ascent-record", "Record an ascent, points computed.", climbing_ascent_record),
    ("fall-record", "Record a fall.", climbing_fall),
    ("falls", "Fall register (manager).", climbing_falls),
    ("routes-due", "Routes retiring soon (manager).", climbing_routes_due),
    ("position", "One wall's routes and money (manager).", climbing_position),
    ("summary", "Climbing summary over a window (manager).", climbing_summary_cmd),
)
