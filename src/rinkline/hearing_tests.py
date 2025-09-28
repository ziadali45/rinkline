"""Hearing tests: booths, audiometers, thresholds, and referrals.

Rules unique to this slice:
- Each appointment kind books the booth for exact minutes, and
  the booth and the audiometer each host one patient at a time;
  both clashes are counted in the booking transaction.
- A test completes only with thresholds at the four pure-tone
  frequencies in each ear; the averages and grades derive in
  tenths of a decibel, never rounded decibels.
- Asymmetry of fifteen decibels or a severe average raises a
  referral in the completing transaction, urgent when severe.
- Audiometer calibration lapses after a year, drift past five
  decibels sidelines the unit, and check-in refuses a booth
  louder than its stated ambient limit.
- Patient names, thresholds, and referrals are sensitive:
  registers, completion, positions, and the summary need a
  manager. Check-in, threshold records, and calibrations are
  operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.hearing_tests_services import APPOINTMENT_KINDS as APPOINTMENT_KINDS
from rinkline.hearing_tests_services import APPOINTMENT_SPEC as APPOINTMENT_SPEC
from rinkline.hearing_tests_services import APPOINTMENT_STATUSES as APPOINTMENT_STATUSES
from rinkline.hearing_tests_services import ASYMMETRY_LIMIT_DB_TENTHS as ASYMMETRY_LIMIT_DB_TENTHS
from rinkline.hearing_tests_services import AUDIOMETER_SPEC as AUDIOMETER_SPEC
from rinkline.hearing_tests_services import BOOTH_SPEC as BOOTH_SPEC
from rinkline.hearing_tests_services import CALIBRATION_SPEC as CALIBRATION_SPEC
from rinkline.hearing_tests_services import CALIBRATION_VALID_DAYS as CALIBRATION_VALID_DAYS
from rinkline.hearing_tests_services import DEVIATION_LIMIT_DB_TENTHS as DEVIATION_LIMIT_DB_TENTHS
from rinkline.hearing_tests_services import EARS as EARS
from rinkline.hearing_tests_services import FREQUENCIES_HZ as FREQUENCIES_HZ
from rinkline.hearing_tests_services import KIND_FEE_CENTS as KIND_FEE_CENTS
from rinkline.hearing_tests_services import KIND_MINUTES as KIND_MINUTES
from rinkline.hearing_tests_services import PTA_FREQUENCIES_HZ as PTA_FREQUENCIES_HZ
from rinkline.hearing_tests_services import REFERRAL_REASONS as REFERRAL_REASONS
from rinkline.hearing_tests_services import REFERRAL_SPEC as REFERRAL_SPEC
from rinkline.hearing_tests_services import REFERRAL_STATUSES as REFERRAL_STATUSES
from rinkline.hearing_tests_services import REFERRAL_URGENCIES as REFERRAL_URGENCIES
from rinkline.hearing_tests_services import SEVERE_PTA_DB_TENTHS as SEVERE_PTA_DB_TENTHS
from rinkline.hearing_tests_services import SPECS as SPECS
from rinkline.hearing_tests_services import THRESHOLD_SPEC as THRESHOLD_SPEC
from rinkline.hearing_tests_services import appointment_minutes as appointment_minutes
from rinkline.hearing_tests_services import audiometer_position as audiometer_position
from rinkline.hearing_tests_services import book_hearing as book_hearing
from rinkline.hearing_tests_services import calibration_due_at as calibration_due_at
from rinkline.hearing_tests_services import calibrations_due as calibrations_due
from rinkline.hearing_tests_services import cancel_hearing as cancel_hearing
from rinkline.hearing_tests_services import check_in_hearing as check_in_hearing
from rinkline.hearing_tests_services import complete_hearing as complete_hearing
from rinkline.hearing_tests_services import hearing_fee_cents as hearing_fee_cents
from rinkline.hearing_tests_services import hearing_grade as hearing_grade
from rinkline.hearing_tests_services import hearing_refund_cents as hearing_refund_cents
from rinkline.hearing_tests_services import hearing_summary as hearing_summary
from rinkline.hearing_tests_services import pta_tenths as pta_tenths
from rinkline.hearing_tests_services import quote_hearing as quote_hearing
from rinkline.hearing_tests_services import record_calibration as record_calibration
from rinkline.hearing_tests_services import record_threshold as record_threshold
from rinkline.hearing_tests_services import referral_reason as referral_reason

# -- CLI layer -------------------------------------------------------
hearing_catalogue = commands.catalogue_of(
    appointment_kinds=APPOINTMENT_KINDS,
    frequencies_hz=FREQUENCIES_HZ,
    calibration_valid_days=CALIBRATION_VALID_DAYS,
)
hearing_quote = commands.calculator(quote_hearing, "kind", "concession:flag")
hearing_booths = commands.lister("hearing_booths", order="code", filters=("status",))
hearing_booth_add = commands.creator(
    "hearing_booths", ("code", "room_label", "max_ambient_db_tenths")
)
hearing_audiometers = commands.lister("hearing_audiometers", order="code", filters=("status",))
hearing_audiometer_add = commands.creator("hearing_audiometers", ("code", "model", "calibrated_at"))
hearing_book = commands.delegate(
    book_hearing,
    "booth_id:int",
    "audiometer_id:int",
    "patient_name",
    "patient_email",
    "kind",
    "starts_at:datestr",
    "concession:flag",
)
hearing_appointments = commands.lister(
    "hearing_appointments",
    order="starts_at",
    filters=("kind", "status"),
    int_filters=("booth_id",),
)
hearing_cancel = commands.delegate(cancel_hearing, "id:int", "cancelled_at:datestr")
hearing_check_in = commands.delegate(
    check_in_hearing, "id:int", "at:datestr", "ambient_db_tenths:int"
)
hearing_threshold = commands.delegate(
    record_threshold,
    "appointment_id:int",
    "ear",
    "frequency_hz:int",
    "threshold_db:int",
    "masked:flag",
    "tested_at:datestr",
)
hearing_thresholds = commands.lister(
    "hearing_thresholds",
    order="tested_at",
    filters=("ear", "status"),
    int_filters=("appointment_id",),
)
hearing_complete = commands.delegate(complete_hearing, "id:int", "completed_at:datestr")
hearing_referrals = commands.lister(
    "hearing_referrals", order="referred_at", filters=("reason", "status", "urgency")
)
hearing_referral_send = commands.transitioner("hearing_referrals", "sent")
hearing_calibration = commands.delegate(
    record_calibration,
    "audiometer_id:int",
    "calibrated_at:datestr",
    "@actor",
    "deviation_db_tenths:int",
)
hearing_calibrations = commands.lister(
    "hearing_calibrations",
    order="calibrated_at",
    filters=("status",),
    int_filters=("audiometer_id",),
)
hearing_calibrations_due = commands.delegate(calibrations_due, "at:date", "within_days:int=30")
hearing_position = commands.delegate(audiometer_position, "audiometer_id:int")
hearing_summary_cmd = commands.delegate(hearing_summary, "window")

COMMANDS = commands.registry(
    "hearing",
    ("catalogue", "Appointment kinds and frequencies.", hearing_catalogue),
    ("quote", "Minutes and fee for a test kind.", hearing_quote),
    ("booths", "Booth register (manager).", hearing_booths),
    ("booth-add", "Add a hearing booth (manager).", hearing_booth_add),
    ("audiometers", "Audiometer register (manager).", hearing_audiometers),
    ("audiometer-add", "Add an audiometer (manager).", hearing_audiometer_add),
    ("book", "Book a hearing test (manager).", hearing_book),
    ("appointments", "Appointment register (manager).", hearing_appointments),
    ("booking-cancel", "Cancel on the refund ladder (manager).", hearing_cancel),
    ("check-in", "Check a patient in, booth quiet.", hearing_check_in),
    ("threshold-record", "Record one threshold.", hearing_threshold),
    ("thresholds", "Threshold register (manager).", hearing_thresholds),
    ("complete", "Complete a test, referral derived (manager).", hearing_complete),
    ("referrals", "Referral register (manager).", hearing_referrals),
    ("referral-send", "Send a referral onward (manager).", hearing_referral_send),
    ("calibration", "Calibrate an audiometer.", hearing_calibration),
    ("calibrations", "Calibration register (manager).", hearing_calibrations),
    ("calibrations-due", "Calibrations lapsing soon (manager).", hearing_calibrations_due),
    ("position", "One audiometer's tests and referrals (manager).", hearing_position),
    ("summary", "Hearing summary over a window (manager).", hearing_summary_cmd),
)
