"""Sauna: cabins, heat readings, cleanings, faults, and incidents.

Rules unique to this slice:
- Each cabin kind carries its own heat and humidity band in
  tenths of a degree and basis points; a reading passes only
  inside both, and dangerous heat sidelines the cabin at once.
- Fees run per guest per started quarter-hour, private hire lifts
  by half and needs the cabin empty, and overlapping parties are
  summed against capacity in the booking transaction.
- Check-in demands a fresh passed reading and a fresh cleaning,
  both stated against the booking start, never assumed.
- A severe fault takes the cabin out of service in the reporting
  transaction and it returns only when no fault stands open.
- Guest names, incidents, and money are sensitive: registers,
  positions, and the summary need a manager. Readings, cleanings,
  check-in, fault reports, and incident records are operator
  work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.sauna_services import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.sauna_services import BOOKING_SPEC as BOOKING_SPEC
from rinkline.sauna_services import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.sauna_services import CABIN_KINDS as CABIN_KINDS
from rinkline.sauna_services import CABIN_SPEC as CABIN_SPEC
from rinkline.sauna_services import CLEANING_FRESH_MINUTES as CLEANING_FRESH_MINUTES
from rinkline.sauna_services import CLEANING_SPEC as CLEANING_SPEC
from rinkline.sauna_services import FAULT_KINDS as FAULT_KINDS
from rinkline.sauna_services import FAULT_SIDELINE_SEVERITY as FAULT_SIDELINE_SEVERITY
from rinkline.sauna_services import FAULT_SPEC as FAULT_SPEC
from rinkline.sauna_services import FAULT_STATUSES as FAULT_STATUSES
from rinkline.sauna_services import HEAT_BANDS as HEAT_BANDS
from rinkline.sauna_services import INCIDENT_KINDS as INCIDENT_KINDS
from rinkline.sauna_services import INCIDENT_SPEC as INCIDENT_SPEC
from rinkline.sauna_services import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.sauna_services import PRIVATE_UPLIFT_BASIS_POINTS as PRIVATE_UPLIFT_BASIS_POINTS
from rinkline.sauna_services import READING_FRESH_MINUTES as READING_FRESH_MINUTES
from rinkline.sauna_services import READING_SPEC as READING_SPEC
from rinkline.sauna_services import SPECS as SPECS
from rinkline.sauna_services import book_sauna as book_sauna
from rinkline.sauna_services import cabin_position as cabin_position
from rinkline.sauna_services import cancel_sauna_booking as cancel_sauna_booking
from rinkline.sauna_services import check_in_sauna as check_in_sauna
from rinkline.sauna_services import cleaning_ml as cleaning_ml
from rinkline.sauna_services import cooldown_until as cooldown_until
from rinkline.sauna_services import faults_overdue as faults_overdue
from rinkline.sauna_services import heat_band as heat_band
from rinkline.sauna_services import max_exposure_minutes as max_exposure_minutes
from rinkline.sauna_services import quote_sauna as quote_sauna
from rinkline.sauna_services import reading_passes as reading_passes
from rinkline.sauna_services import record_cleaning as record_cleaning
from rinkline.sauna_services import record_incident as record_incident
from rinkline.sauna_services import record_reading as record_reading
from rinkline.sauna_services import report_fault as report_fault
from rinkline.sauna_services import resolve_fault as resolve_fault
from rinkline.sauna_services import sauna_blocks as sauna_blocks
from rinkline.sauna_services import sauna_fee_cents as sauna_fee_cents
from rinkline.sauna_services import sauna_refund_cents as sauna_refund_cents
from rinkline.sauna_services import sauna_summary as sauna_summary
from rinkline.sauna_services import tenths_from_celsius as tenths_from_celsius

# -- CLI layer -------------------------------------------------------
sauna_catalogue = commands.catalogue_of(
    cabin_kinds=CABIN_KINDS,
    block_minutes=BLOCK_MINUTES,
    max_session_minutes=MAX_SESSION_MINUTES,
    fault_kinds=FAULT_KINDS,
    incident_kinds=INCIDENT_KINDS,
)
sauna_quote = commands.calculator(
    quote_sauna,
    "block_cents:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "guests:int",
    "private:flag",
    "kind",
)
sauna_cabins = commands.lister("sauna_cabins", order="code", filters=("kind", "status"))
sauna_cabin_add = commands.creator(
    "sauna_cabins", ("code", "name", "kind", "capacity", "block_cents")
)
sauna_book = commands.delegate(
    book_sauna,
    "cabin_id:int",
    "guest_name",
    "guest_email",
    "starts_at:datestr",
    "ends_at:datestr",
    "guests:int",
    "private:flag",
)
sauna_bookings = commands.lister(
    "sauna_bookings", order="starts_at", filters=("status",), int_filters=("cabin_id",)
)
sauna_cancel = commands.delegate(cancel_sauna_booking, "id:int", "cancelled_at:datestr")
sauna_reading = commands.delegate(
    record_reading,
    "cabin_id:int",
    "read_at:datestr",
    "tenths_c:int",
    "humidity_basis_points:int",
    "@actor",
)
sauna_readings = commands.lister(
    "sauna_readings", order="read_at", filters=("status",), int_filters=("cabin_id",)
)
sauna_cleaning = commands.delegate(record_cleaning, "cabin_id:int", "cleaned_at:datestr", "@actor")
sauna_cleanings = commands.lister(
    "sauna_cleanings", order="cleaned_at", filters=("status",), int_filters=("cabin_id",)
)
sauna_check_in = commands.delegate(check_in_sauna, "id:int", "at:datestr")
sauna_fault_report = commands.delegate(
    report_fault, "cabin_id:int", "reported_at:datestr", "fault", "severity:int"
)
sauna_faults = commands.lister(
    "sauna_faults", order="reported_at", filters=("fault", "status"), int_filters=("cabin_id",)
)
sauna_fault_resolve = commands.delegate(resolve_fault, "id:int", "cost_cents:int")
sauna_faults_overdue = commands.delegate(faults_overdue, "at:date", "older_than_days:int=7")
sauna_incident = commands.delegate(
    record_incident,
    "booking_id:int",
    "occurred_at:datestr",
    "kind",
    "minutes_in:int",
    "ambulance:flag",
    "@actor",
)
sauna_incidents = commands.lister(
    "sauna_incidents",
    order="occurred_at",
    filters=("kind", "status"),
    int_filters=("booking_id",),
)
sauna_position = commands.delegate(cabin_position, "cabin_id:int")
sauna_summary_cmd = commands.delegate(sauna_summary, "window")

COMMANDS = commands.registry(
    "sauna",
    ("catalogue", "Cabin kinds and session limits.", sauna_catalogue),
    ("quote", "Fee, blocks, and heat band for a party.", sauna_quote),
    ("cabins", "Cabin register (manager).", sauna_cabins),
    ("cabin-add", "Add a sauna cabin (manager).", sauna_cabin_add),
    ("book", "Book guests into a cabin (manager).", sauna_book),
    ("bookings", "Booking register (manager).", sauna_bookings),
    ("booking-cancel", "Cancel on the refund ladder (manager).", sauna_cancel),
    ("reading", "Record heat and humidity.", sauna_reading),
    ("readings", "Reading register (manager).", sauna_readings),
    ("cleaning", "Record a cabin cleaning.", sauna_cleaning),
    ("cleanings", "Cleaning register (manager).", sauna_cleanings),
    ("check-in", "Check guests in.", sauna_check_in),
    ("fault-report", "Report a cabin fault.", sauna_fault_report),
    ("faults", "Fault register (manager).", sauna_faults),
    ("fault-resolve", "Close a fault, cabin returns (manager).", sauna_fault_resolve),
    ("faults-overdue", "Faults standing too long (manager).", sauna_faults_overdue),
    ("incident-record", "Record a sauna incident.", sauna_incident),
    ("incidents", "Incident register (manager).", sauna_incidents),
    ("position", "One cabin's bookings and faults (manager).", sauna_position),
    ("summary", "Sauna summary over a window (manager).", sauna_summary_cmd),
)
