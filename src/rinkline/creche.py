"""Creche: supervised childcare while guardians skate.

Rules unique to this slice:
- A child registers into an age-banded room, and the band is
  checked again at the booking's start date, so a child who
  ages out between registering and skating is refused at
  booking, not turned away at the creche door.
- Places are counted against the room capacity across every
  overlapping live booking in the creating transaction; a
  full room refuses however short the overlap.
- Staffing follows the tighter of two ratios: one staff per
  four children, one per three under two. A ratio check
  records the computed pass or fail, never the checker's
  opinion of it.
- Fees are exact half-hour blocks from an hourly rate that
  must split evenly into cents; refunds step down by notice
  given, full at two days and half at one.
- An incident closes only once the guardian notification is
  stamped, and a checked-in child past the pickup grace is
  listed with the guardian to call.
- Child and guardian names are sensitive: registers,
  bookings, positions, and the summary need a manager.
  Check-in, pickup, and ratio checks are operator work; the
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.creche_services import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CHILD_SPEC,
    CHILDREN_PER_STAFF,
    INCIDENT_KINDS,
    INCIDENT_SPEC,
    LATE_PICKUP_GRACE_MINUTES,
    MAX_BOOKING_MINUTES,
    MIN_BOOKING_MINUTES,
    RATIO_SPEC,
    ROOM_SPEC,
    SPECS,
    UNDER_TWO_PER_STAFF,
    age_months,
    book_place,
    cancel_booking,
    close_incident,
    creche_summary,
    fee_cents,
    guardian_history,
    overdue_pickups,
    quote_place,
    record_ratio_check,
    refund_cents,
    register_child,
    room_position,
    staff_needed,
)

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CHILDREN_PER_STAFF",
    "CHILD_SPEC",
    "COMMANDS",
    "INCIDENT_KINDS",
    "INCIDENT_SPEC",
    "LATE_PICKUP_GRACE_MINUTES",
    "MAX_BOOKING_MINUTES",
    "MIN_BOOKING_MINUTES",
    "RATIO_SPEC",
    "ROOM_SPEC",
    "SPECS",
    "UNDER_TWO_PER_STAFF",
    "age_months",
    "book",
    "book_place",
    "booking_cancel",
    "bookings",
    "cancel_booking",
    "catalogue",
    "check_in",
    "child_add",
    "children",
    "close_incident",
    "creche_summary",
    "fee_cents",
    "guardian_history",
    "incident_add",
    "incident_close",
    "incidents",
    "overdue",
    "overdue_pickups",
    "pickup",
    "position",
    "quote",
    "quote_place",
    "ratio_check",
    "record_ratio_check",
    "refund_cents",
    "register_child",
    "room_add",
    "room_position",
    "rooms",
    "staff_needed",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    incident_kinds=INCIDENT_KINDS,
    children_per_staff=CHILDREN_PER_STAFF,
    under_two_per_staff=UNDER_TWO_PER_STAFF,
    min_booking_minutes=MIN_BOOKING_MINUTES,
    max_booking_minutes=MAX_BOOKING_MINUTES,
)
quote = commands.calculator(quote_place, "hourly_cents:int", "minutes:int", "children_present:int")
rooms = commands.lister("creche_rooms", order="label", filters=("status",))
room_add = commands.creator(
    "creche_rooms",
    ("label", "capacity", "min_age_months", "max_age_months", "hourly_cents"),
)
children = commands.lister(
    "creche_children", order="child_name", filters=("status",), int_filters=("room_id",)
)
child_add = commands.delegate(
    register_child,
    "room_id:int",
    "child_name",
    "guardian_name",
    "guardian_email",
    "date_of_birth:datestr",
    "registered_at:datestr",
    "allergy_note?",
)
book = commands.delegate(
    book_place, "child_id:int", "starts_at:datestr", "ends_at:datestr", "booked_at:datestr"
)
bookings = commands.lister(
    "creche_bookings", order="starts_at", filters=("status",), int_filters=("child_id",)
)
check_in = commands.transitioner("creche_bookings", "checked_in")
pickup = commands.transitioner("creche_bookings", "completed")
booking_cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at:datestr")
ratio_check = commands.delegate(
    record_ratio_check,
    "room_id:int",
    "checked_at:datestr",
    "checker_name",
    "children_present:int",
    "under_two_present:int",
    "staff_present:int",
)
incident_add = commands.creator(
    "creche_incidents", ("child_id", "occurred_at", "kind", "description")
)
incidents = commands.lister(
    "creche_incidents", order="occurred_at", filters=("kind", "status"), int_filters=("child_id",)
)
incident_close = commands.delegate(close_incident, "id:int", "guardian_notified_at:datestr")
overdue = commands.delegate(overdue_pickups, "at:date")
position = commands.delegate(room_position, "room_id:int")
summary = commands.delegate(creche_summary, "window")

COMMANDS = commands.registry(
    "creche",
    ("catalogue", "Ratios, incident kinds, booking bounds.", catalogue),
    ("quote", "Fee and staffing for a place.", quote),
    ("rooms", "Creche room register (manager).", rooms),
    ("room-add", "Add an age-banded room (manager).", room_add),
    ("children", "Registered children (manager).", children),
    ("child-add", "Register a child (manager).", child_add),
    ("book", "Book a place (manager).", book),
    ("bookings", "Booking register (manager).", bookings),
    ("check-in", "Check a child in.", check_in),
    ("pickup", "Complete a booking at pickup.", pickup),
    ("booking-cancel", "Cancel on the refund ladder (manager).", booking_cancel),
    ("ratio-check", "Record a staffing ratio check.", ratio_check),
    ("incident-add", "Record an incident.", incident_add),
    ("incidents", "Incident register (manager).", incidents),
    ("incident-close", "Close after guardian notified (manager).", incident_close),
    ("overdue", "Children past pickup grace (manager).", overdue),
    ("position", "One room's children and money (manager).", position),
    ("summary", "Creche summary over a window (manager).", summary),
)
