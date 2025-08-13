"""Sensory room: calm sessions beside the noisy rink.

Rules unique to this slice:
- A session runs the room's fixed length, and the next party
  waits out a fifteen-minute changeover on both sides, so a
  booking that merely touches the previous one is refused
  inside the transaction.
- The fee is flat per session, never per head; a party over
  the room capacity is refused outright rather than
  surcharged into a room that stops being calm.
- Calm is measured, not asserted: a reading passes only when
  sound and light both sit at or under the room ceilings,
  and the stored verdict is the computed one.
- Equipment carries a weekly cleaning clock; a weighted
  blanket is laundered or steamed, and a wipe recorded
  against it is refused as the wrong method.
- Booker names and refund money are sensitive: registers,
  positions, and the summary need a manager. Check-in,
  cleaning, and readings are operator work; the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.sensory_room_services import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CHANGEOVER_MINUTES,
    CLEANING_INTERVAL_DAYS,
    CLEANING_METHODS,
    CLEANING_SPEC,
    EQUIPMENT_KINDS,
    EQUIPMENT_SPEC,
    READING_SPEC,
    ROOM_SPEC,
    SPECS,
    book_session,
    cancel_booking,
    cleaning_due_at,
    cleaning_due_list,
    equipment_history,
    quote_session,
    reading_passes,
    record_cleaning,
    record_reading,
    refund_cents,
    room_position,
    sensory_summary,
    session_fee_cents,
)

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CHANGEOVER_MINUTES",
    "CLEANING_INTERVAL_DAYS",
    "CLEANING_METHODS",
    "CLEANING_SPEC",
    "COMMANDS",
    "EQUIPMENT_KINDS",
    "EQUIPMENT_SPEC",
    "READING_SPEC",
    "ROOM_SPEC",
    "SPECS",
    "book",
    "book_session",
    "booking_cancel",
    "bookings",
    "cancel_booking",
    "catalogue",
    "check_in",
    "clean",
    "cleaning_due",
    "cleaning_due_at",
    "cleaning_due_list",
    "complete",
    "equipment",
    "equipment_add",
    "equipment_history",
    "position",
    "quote",
    "quote_session",
    "reading",
    "reading_passes",
    "record_cleaning",
    "record_reading",
    "refund_cents",
    "room_add",
    "room_position",
    "rooms",
    "sensory_summary",
    "session_fee_cents",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    equipment_kinds=EQUIPMENT_KINDS,
    cleaning_methods=CLEANING_METHODS,
    changeover_minutes=CHANGEOVER_MINUTES,
    cleaning_interval_days=CLEANING_INTERVAL_DAYS,
)
quote = commands.calculator(quote_session, "price_cents:int", "party_size:int", "capacity:int")
rooms = commands.lister("sensory_rooms", order="label", filters=("status",))
room_add = commands.creator(
    "sensory_rooms",
    ("label", "capacity", "max_decibels", "max_lux", "session_minutes", "price_cents"),
)
book = commands.delegate(
    book_session,
    "room_id:int",
    "booker_name",
    "booker_email",
    "starts_at:datestr",
    "party_size:int",
    "booked_at:datestr",
)
bookings = commands.lister(
    "sensory_bookings", order="starts_at", filters=("status",), int_filters=("room_id",)
)
check_in = commands.transitioner("sensory_bookings", "checked_in")
complete = commands.transitioner("sensory_bookings", "completed")
booking_cancel = commands.delegate(cancel_booking, "id:int", "cancelled_at:datestr")
equipment = commands.lister(
    "sensory_equipment", order="code", filters=("kind", "status"), int_filters=("room_id",)
)
equipment_add = commands.creator(
    "sensory_equipment", ("room_id", "code", "kind", "last_cleaned_at")
)
clean = commands.delegate(
    record_cleaning, "equipment_id:int", "cleaned_at:datestr", "method", "cleaner_name"
)
reading = commands.delegate(
    record_reading, "room_id:int", "read_at:datestr", "decibels:int", "lux:int", "reader_name"
)
cleaning_due = commands.delegate(cleaning_due_list, "at:date")
position = commands.delegate(room_position, "room_id:int")
summary = commands.delegate(sensory_summary, "window")

COMMANDS = commands.registry(
    "sensory",
    ("catalogue", "Equipment kinds, methods, changeover.", catalogue),
    ("quote", "Flat fee and headroom for a party.", quote),
    ("rooms", "Sensory room register (manager).", rooms),
    ("room-add", "Add a sensory room (manager).", room_add),
    ("book", "Book a calm session (manager).", book),
    ("bookings", "Booking register (manager).", bookings),
    ("check-in", "Check a party in.", check_in),
    ("complete", "Complete a checked-in session.", complete),
    ("booking-cancel", "Cancel on the refund ladder (manager).", booking_cancel),
    ("equipment", "Equipment register (manager).", equipment),
    ("equipment-add", "Add equipment (manager).", equipment_add),
    ("clean", "Record an equipment clean.", clean),
    ("reading", "Record sound and light levels.", reading),
    ("cleaning-due", "Equipment past its cleaning clock (manager).", cleaning_due),
    ("position", "One room's sessions and readings (manager).", position),
    ("summary", "Sensory summary over a window (manager).", summary),
)
