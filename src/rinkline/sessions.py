"""Public sessions and admissions.

Rules unique to this slice:
- Capacity is derived from ice area (one skater per 8 m²) unless the
  manager pins a lower number; asking for more than the ice can hold is
  rejected, never silently clamped.
- Sessions on the same sheet may not overlap (back-to-back is fine),
  and a session lasts between 30 minutes and 4 hours.
- Admission price depends on category: child 60%, concession 75% of
  base, rounded to the nearest cent. Refunds only before the start.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.group_bookings import (
    CATEGORY_FACTOR,
    _enrich_session,
    _enrich_show,
    _validate_admission,
    _validate_session,
    admission_price_cents,
    capacity_for_area,
    refund,
)
from rinkline.store import Spec, count, money, ref, stamp, status, text

__all__ = [
    "CATEGORY_FACTOR",
    "admission_price_cents",
    "capacity_for_area",
    "refund",
]


SESSION_SPEC = Spec(
    table="sessions",
    fields=(
        ref("sheet_id"),
        text("title", 120),
        stamp("starts_at"),
        stamp("ends_at"),
        count("capacity", maximum=2000, default=0),
        money("base_price_cents", maximum=100_000),
        status("scheduled", ("scheduled", "cancelled", "finished")),
    ),
    transitions={"scheduled": ("cancelled", "finished")},
    validate=_validate_session,
)


ADMISSION_SPEC = Spec(
    table="admissions",
    fields=(
        ref("session_id"),
        text("skater_name"),
        text("category", default="adult", choices=tuple(CATEGORY_FACTOR)),
        money("price_cents", default=0),
        status("admitted", ("admitted", "refunded")),
    ),
    transitions={"admitted": ("refunded",)},
    before_create=_validate_admission,
)

SPECS = {SESSION_SPEC.table: SESSION_SPEC, ADMISSION_SPEC.table: ADMISSION_SPEC}


add_session = commands.creator(
    "sessions", ("sheet_id", "title", "starts_at", "ends_at", "capacity", "base_price_cents")
)
list_sessions = commands.lister(
    "sessions", order="starts_at", int_filters=("sheet_id",), enrich=_enrich_session
)
show_session = commands.shower("sessions", enrich=_enrich_show)
cancel_session = commands.transitioner("sessions", "cancelled")
admit = commands.creator("admissions", ("session_id", "skater_name", "category"))


COMMANDS = (
    commands.cmd("sessions add", "Schedule a session on a sheet.", add_session),
    commands.cmd("sessions list", "List sessions with places left.", list_sessions),
    commands.cmd("sessions show", "Show a session and its admissions.", show_session),
    commands.cmd("sessions cancel", "Cancel a scheduled session.", cancel_session),
    commands.cmd("sessions admit", "Admit a skater (capacity-checked).", admit),
)
