"""Vaccination clinic: batches, cold chain, slots, and doses.

Rules unique to this slice:
- The fridge band is two to eight degrees stated in tenths; a
  failed check quarantines the batch in the same transaction,
  and a session cannot run past its batch's expiry.
- Slots are exact minutes per station, counted live in the
  booking transaction, and consent is recorded before a slot
  is held, never assumed at the door.
- A dose draws down its session's batch in the creating
  transaction, wastage counts against the same stock, and the
  observation wait is stated in exact minutes.
- Patient names are sensitive: registers, positions, and the
  summary need a manager. Arrivals and fridge checks are
  operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.vaccination_services import (
    APPOINTMENT_SPEC,
    APPOINTMENT_STATUSES,
    BATCH_SPEC,
    COLD_CHAIN_MAX_TENTHS_C,
    COLD_CHAIN_MIN_TENTHS_C,
    DOSE_SPEC,
    FRIDGE_SPEC,
    OBSERVATION_MINUTES,
    SESSION_SPEC,
    SESSION_STATUSES,
    SLOT_MINUTES,
    SPECS,
    VACCINE_KINDS,
    WASTAGE_SPEC,
    batch_position,
    book_appointment,
    cold_chain_passes,
    expiring_batches,
    observation_until,
    quote_session,
    record_dose,
    record_fridge_check,
    slots_in_session,
    tenths_from_celsius,
    vaccination_summary,
    wastage_basis_points,
)

__all__ = (
    "APPOINTMENT_SPEC",
    "APPOINTMENT_STATUSES",
    "BATCH_SPEC",
    "COLD_CHAIN_MAX_TENTHS_C",
    "COLD_CHAIN_MIN_TENTHS_C",
    "COMMANDS",
    "DOSE_SPEC",
    "FRIDGE_SPEC",
    "OBSERVATION_MINUTES",
    "SESSION_SPEC",
    "SESSION_STATUSES",
    "SLOT_MINUTES",
    "SPECS",
    "VACCINE_KINDS",
    "WASTAGE_SPEC",
    "appointments",
    "arrive",
    "batch_add",
    "batch_position",
    "batches",
    "book",
    "book_appointment",
    "catalogue",
    "cold_chain_passes",
    "dose",
    "expiring",
    "expiring_batches",
    "fridge_check",
    "observation_until",
    "position",
    "quote",
    "quote_session",
    "record_dose",
    "record_fridge_check",
    "session_add",
    "session_close",
    "session_open",
    "sessions",
    "slots_in_session",
    "summary",
    "tenths_from_celsius",
    "vaccination_summary",
    "wastage",
    "wastage_basis_points",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    vaccine_kinds=VACCINE_KINDS,
    slot_minutes=SLOT_MINUTES,
    observation_minutes=OBSERVATION_MINUTES,
)
quote = commands.calculator(quote_session, "starts_at", "ends_at", "stations:int")
batches = commands.lister("vaccine_batches", order="expires_at", filters=("kind", "status"))
batch_add = commands.creator(
    "vaccine_batches",
    ("lot_code", "kind", "doses", "received_at", "expires_at", "cost_cents"),
)
sessions = commands.lister("vaccination_sessions", order="starts_at", filters=("status",))
session_add = commands.creator(
    "vaccination_sessions", ("batch_id", "venue_label", "starts_at", "ends_at", "stations")
)
session_open = commands.transitioner("vaccination_sessions", "open")
session_close = commands.transitioner("vaccination_sessions", "closed")
book = commands.delegate(
    book_appointment,
    "session_id:int",
    "patient_name",
    "patient_email",
    "slot_at:datestr",
    "consent:flag",
)
appointments = commands.lister(
    "vaccination_appointments",
    order="slot_at",
    filters=("status",),
    int_filters=("session_id",),
)
arrive = commands.transitioner("vaccination_appointments", "arrived")
dose = commands.delegate(record_dose, "appointment_id:int", "vaccinated_at:datestr", "@actor")
fridge_check = commands.delegate(
    record_fridge_check, "batch_id:int", "checked_at:datestr", "tenths_c:int", "@actor"
)
wastage = commands.creator("vaccination_wastage", ("batch_id", "wasted_at", "doses", "reason"))
expiring = commands.delegate(expiring_batches, "at:date", "within_days:int=30")
position = commands.delegate(batch_position, "batch_id:int")
summary = commands.delegate(vaccination_summary, "window")

COMMANDS = commands.registry(
    "vaccination",
    ("catalogue", "Vaccine kinds, slot and wait minutes.", catalogue),
    ("quote", "Slots for a session shape.", quote),
    ("batches", "Batch register (manager).", batches),
    ("batch-add", "Receive a vaccine batch (manager).", batch_add),
    ("sessions", "Session register (manager).", sessions),
    ("session-add", "Schedule a clinic session (manager).", session_add),
    ("session-open", "Open a session.", session_open),
    ("session-close", "Close a session (manager).", session_close),
    ("book", "Book a slot with consent (manager).", book),
    ("appointments", "Appointment register (manager).", appointments),
    ("arrive", "Mark a patient arrived.", arrive),
    ("dose", "Give a dose, stock counted (manager).", dose),
    ("fridge-check", "Check the fridge band.", fridge_check),
    ("wastage", "Record wasted doses (manager).", wastage),
    ("expiring", "Batches expiring soon (manager).", expiring),
    ("position", "One batch's doses and wastage (manager).", position),
    ("summary", "Vaccination summary over a window (manager).", summary),
)
