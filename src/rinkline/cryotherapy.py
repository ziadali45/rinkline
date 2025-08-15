"""Cryotherapy chamber: whole-body cold sessions for skaters.

Rules unique to this slice:
- Nobody books unscreened: the latest screening on file by
  email must have cleared inside its validity window, and a
  later failed screening overrides an earlier pass.
- Exposure caps tighten as the chamber gets colder, and a
  session may not ask a chamber below its floor temperature;
  both are refused inside the creating transaction.
- Fees run per started minute, refunds step down by notice,
  and nitrogen boil-off is estimated in whole millilitres
  from the exposure actually booked.
- Room oxygen is a hard floor in basis points: a check under
  it records a computed failure, because nitrogen displaces
  the air the operator breathes.
- Client names, screening pressures, and refund money are
  sensitive: registers, positions, and the summary need a
  manager. Screening, oxygen checks, and completion are
  operator work; the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.cryotherapy_services import (
    BOOKING_STATUSES,
    CHAMBER_SPEC,
    MAX_DIASTOLIC,
    MAX_SYSTOLIC,
    MIN_OXYGEN_BASIS_POINTS,
    NITROGEN_ML_PER_MINUTE,
    NITROGEN_SPEC,
    OXYGEN_SPEC,
    SCREENING_SPEC,
    SCREENING_VALID_DAYS,
    SESSION_GAP_MINUTES,
    SESSION_SPEC,
    SPECS,
    book_session,
    cancel_session,
    chamber_position,
    client_history,
    cryo_summary,
    fee_cents,
    max_duration_seconds,
    ml_from_litres,
    nitrogen_ml,
    quote_session,
    record_oxygen_check,
    record_screening,
    refund_cents,
    screening_clears,
    screening_expiring,
)

__all__ = (
    "BOOKING_STATUSES",
    "CHAMBER_SPEC",
    "COMMANDS",
    "MAX_DIASTOLIC",
    "MAX_SYSTOLIC",
    "MIN_OXYGEN_BASIS_POINTS",
    "NITROGEN_ML_PER_MINUTE",
    "NITROGEN_SPEC",
    "OXYGEN_SPEC",
    "SCREENING_SPEC",
    "SCREENING_VALID_DAYS",
    "SESSION_GAP_MINUTES",
    "SESSION_SPEC",
    "SPECS",
    "book",
    "book_session",
    "cancel_session",
    "catalogue",
    "chamber_add",
    "chamber_position",
    "chambers",
    "client_history",
    "complete",
    "cryo_summary",
    "expiring",
    "fee_cents",
    "max_duration_seconds",
    "ml_from_litres",
    "nitrogen_add",
    "nitrogen_ml",
    "oxygen_check",
    "position",
    "quote",
    "quote_session",
    "record_oxygen_check",
    "record_screening",
    "refund_cents",
    "screen",
    "screening_clears",
    "screening_expiring",
    "session_cancel",
    "sessions",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    screening_valid_days=SCREENING_VALID_DAYS,
    max_systolic=MAX_SYSTOLIC,
    max_diastolic=MAX_DIASTOLIC,
    min_oxygen_basis_points=MIN_OXYGEN_BASIS_POINTS,
    session_gap_minutes=SESSION_GAP_MINUTES,
)
quote = commands.calculator(quote_session, "minute_cents:int", "duration_seconds:int", "temp_c:int")
chambers = commands.lister("cryo_chambers", order="label", filters=("status",))
chamber_add = commands.creator("cryo_chambers", ("label", "min_temp_c", "capacity", "minute_cents"))
screen = commands.delegate(
    record_screening,
    "client_email",
    "screened_at:datestr",
    "systolic:int",
    "diastolic:int",
    "screener_name",
)
book = commands.delegate(
    book_session,
    "chamber_id:int",
    "client_name",
    "client_email",
    "starts_at:datestr",
    "duration_seconds:int",
    "temp_c:int",
    "booked_at:datestr",
)
sessions = commands.lister(
    "cryo_sessions", order="starts_at", filters=("status",), int_filters=("chamber_id",)
)
complete = commands.transitioner("cryo_sessions", "completed")
session_cancel = commands.delegate(cancel_session, "id:int", "cancelled_at:datestr")
nitrogen_add = commands.creator(
    "cryo_nitrogen", ("chamber_id", "delivered_at", "volume_ml", "cost_cents")
)
oxygen_check = commands.delegate(
    record_oxygen_check,
    "chamber_id:int",
    "checked_at:datestr",
    "oxygen_basis_points:int",
    "checker_name",
)
expiring = commands.delegate(screening_expiring, "at:date", "days:int=30")
position = commands.delegate(chamber_position, "chamber_id:int")
summary = commands.delegate(cryo_summary, "window")

COMMANDS = commands.registry(
    "cryo",
    ("catalogue", "Screening, pressure, and oxygen floors.", catalogue),
    ("quote", "Fee, cap, and nitrogen for a session.", quote),
    ("chambers", "Chamber register (manager).", chambers),
    ("chamber-add", "Add a cryo chamber (manager).", chamber_add),
    ("screen", "Record a client screening.", screen),
    ("book", "Book a cold session (manager).", book),
    ("sessions", "Session register (manager).", sessions),
    ("complete", "Complete a booked session.", complete),
    ("session-cancel", "Cancel on the refund ladder (manager).", session_cancel),
    ("nitrogen-add", "Record a nitrogen delivery (manager).", nitrogen_add),
    ("oxygen-check", "Record room oxygen levels.", oxygen_check),
    ("expiring", "Screenings lapsing in a horizon (manager).", expiring),
    ("position", "One chamber's sessions and nitrogen (manager).", position),
    ("summary", "Cryo summary over a window (manager).", summary),
)
