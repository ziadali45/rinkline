"""Archery: ranges, bows, sessions, ends, and string inspections.

Rules unique to this slice:
- A lane holds two archers, a session holds lanes times two, and
  the same bow or email cannot shoot a session twice; all three
  are counted live in the booking transaction.
- The per-archer fee is the base plus two cents per metre of
  distance, pinned on the session and copied onto each booking.
- An end scores at most ten per arrow, misses cap the points
  that remain, and only a checked-in archer may record an end.
- String wear over three thousand basis points fails inspection
  and sidelines the bow in the same transaction; a later pass
  returns a maintenance bow to the rack.
- Archer names, scores, and money are sensitive: registers, the
  leaderboard, positions, and the summary need a manager.
  Check-in, end records, and inspections are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.archery_services import ARCHERS_PER_LANE as ARCHERS_PER_LANE
from rinkline.archery_services import BOOKING_SPEC as BOOKING_SPEC
from rinkline.archery_services import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.archery_services import BOW_INSPECTION_DAYS as BOW_INSPECTION_DAYS
from rinkline.archery_services import BOW_KINDS as BOW_KINDS
from rinkline.archery_services import BOW_SPEC as BOW_SPEC
from rinkline.archery_services import BOW_STATUSES as BOW_STATUSES
from rinkline.archery_services import (
    DISTANCE_SURCHARGE_CENTS_PER_M as DISTANCE_SURCHARGE_CENTS_PER_M,
)
from rinkline.archery_services import END_SPEC as END_SPEC
from rinkline.archery_services import HANDICAP_BASIS_POINTS as HANDICAP_BASIS_POINTS
from rinkline.archery_services import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.archery_services import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.archery_services import RANGE_SPEC as RANGE_SPEC
from rinkline.archery_services import SESSION_SPEC as SESSION_SPEC
from rinkline.archery_services import SESSION_STATUSES as SESSION_STATUSES
from rinkline.archery_services import SPECS as SPECS
from rinkline.archery_services import (
    STRING_WEAR_LIMIT_BASIS_POINTS as STRING_WEAR_LIMIT_BASIS_POINTS,
)
from rinkline.archery_services import archery_refund_cents as archery_refund_cents
from rinkline.archery_services import archery_summary as archery_summary
from rinkline.archery_services import basis_points as basis_points
from rinkline.archery_services import book_archer as book_archer
from rinkline.archery_services import bow_inspection_due_at as bow_inspection_due_at
from rinkline.archery_services import bows_due as bows_due
from rinkline.archery_services import cancel_archery_booking as cancel_archery_booking
from rinkline.archery_services import check_in_archer as check_in_archer
from rinkline.archery_services import end_max_points as end_max_points
from rinkline.archery_services import grams_from_kg as grams_from_kg
from rinkline.archery_services import handicap_points as handicap_points
from rinkline.archery_services import leaderboard as leaderboard
from rinkline.archery_services import quote_archery as quote_archery
from rinkline.archery_services import range_position as range_position
from rinkline.archery_services import record_end as record_end
from rinkline.archery_services import record_inspection as record_inspection
from rinkline.archery_services import schedule_session as schedule_session
from rinkline.archery_services import score_basis_points as score_basis_points
from rinkline.archery_services import score_class as score_class
from rinkline.archery_services import session_fee_cents as session_fee_cents

# -- CLI layer -------------------------------------------------------
archery_catalogue = commands.catalogue_of(
    bow_kinds=BOW_KINDS,
    archers_per_lane=ARCHERS_PER_LANE,
    bow_inspection_days=BOW_INSPECTION_DAYS,
    string_wear_limit_basis_points=STRING_WEAR_LIMIT_BASIS_POINTS,
)
archery_quote = commands.calculator(
    quote_archery, "base_cents:int", "distance_m:int", "lanes:int", "arrows:int"
)
archery_ranges = commands.lister("archery_ranges", order="code", filters=("status",))
archery_range_add = commands.creator("archery_ranges", ("code", "name", "lanes", "max_distance_m"))
archery_bows = commands.lister("archery_bows", order="code", filters=("kind", "status"))
archery_bow_add = commands.creator(
    "archery_bows", ("code", "kind", "draw_grams", "length_cm", "inspected_at")
)
archery_sessions = commands.lister(
    "archery_sessions", order="starts_at", filters=("status",), int_filters=("range_id",)
)
archery_session_add = commands.delegate(
    schedule_session,
    "range_id:int",
    "coach_name",
    "starts_at:datestr",
    "ends_at:datestr",
    "distance_m:int",
    "base_cents:int",
)
archery_session_open = commands.transitioner("archery_sessions", "open")
archery_session_complete = commands.transitioner("archery_sessions", "completed")
archery_book = commands.delegate(
    book_archer, "session_id:int", "archer_name", "archer_email", "lane:int", "bow_id:int?"
)
archery_bookings = commands.lister(
    "archery_bookings", order="lane", filters=("status",), int_filters=("session_id",)
)
archery_cancel = commands.delegate(cancel_archery_booking, "id:int", "cancelled_at:datestr")
archery_check_in = commands.delegate(check_in_archer, "id:int", "at:datestr")
archery_end = commands.delegate(
    record_end,
    "booking_id:int",
    "shot_at:datestr",
    "arrows:int",
    "points:int",
    "golds:int",
    "misses:int",
)
archery_ends = commands.lister(
    "archery_ends", order="shot_at", filters=("status",), int_filters=("booking_id",)
)
archery_inspection = commands.delegate(
    record_inspection,
    "bow_id:int",
    "inspected_at:datestr",
    "@actor",
    "string_wear_basis_points:int",
)
archery_inspections = commands.lister(
    "archery_inspections", order="inspected_at", filters=("status",), int_filters=("bow_id",)
)
archery_leaderboard = commands.delegate(leaderboard, "session_id:int")
archery_bows_due = commands.delegate(bows_due, "at:date", "within_days:int=30")
archery_position = commands.delegate(range_position, "range_id:int")
archery_summary_cmd = commands.delegate(archery_summary, "window")

COMMANDS = commands.registry(
    "archery",
    ("catalogue", "Bow kinds and lane capacity.", archery_catalogue),
    ("quote", "Fee, capacity, and end maximum.", archery_quote),
    ("ranges", "Range register (manager).", archery_ranges),
    ("range-add", "Add an archery range (manager).", archery_range_add),
    ("bows", "Bow register (manager).", archery_bows),
    ("bow-add", "Add a bow (manager).", archery_bow_add),
    ("sessions", "Session register (manager).", archery_sessions),
    ("session-add", "Schedule a session (manager).", archery_session_add),
    ("session-open", "Open a session.", archery_session_open),
    ("session-complete", "Complete a session.", archery_session_complete),
    ("book", "Book an archer onto a lane (manager).", archery_book),
    ("bookings", "Booking register (manager).", archery_bookings),
    ("booking-cancel", "Cancel on the refund ladder (manager).", archery_cancel),
    ("check-in", "Check an archer in.", archery_check_in),
    ("end-record", "Record one end of arrows.", archery_end),
    ("ends", "End register (manager).", archery_ends),
    ("inspection", "Inspect a bow's string.", archery_inspection),
    ("inspections", "Inspection register (manager).", archery_inspections),
    ("leaderboard", "Session standings (manager).", archery_leaderboard),
    ("bows-due", "Bows due inspection soon (manager).", archery_bows_due),
    ("position", "One range's sessions and scoring (manager).", archery_position),
    ("summary", "Archery summary over a window (manager).", archery_summary_cmd),
)
