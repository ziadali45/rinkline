"""Domain layer for hearing tests: thresholds, grades, validators, specs.

Split from ``hearing_tests_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``hearing_tests`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, overlaps, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import notice_refund_cents

APPOINTMENT_KINDS = ("screening", "full", "paediatric")
APPOINTMENT_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
EARS = ("left", "right")
FREQUENCIES_HZ = (250, 500, 1_000, 2_000, 4_000, 8_000)
PTA_FREQUENCIES_HZ = (500, 1_000, 2_000, 4_000)
REFERRAL_REASONS = ("asymmetry", "severe_loss", "sudden_loss", "tinnitus")
REFERRAL_URGENCIES = ("routine", "urgent")
REFERRAL_STATUSES = ("open", "sent", "closed")
CALIBRATION_VALID_DAYS = 365
DEVIATION_LIMIT_DB_TENTHS = 50
ASYMMETRY_LIMIT_DB_TENTHS = 150
SEVERE_PTA_DB_TENTHS = 500
KIND_MINUTES = {"screening": 30, "full": 60, "paediatric": 45}
KIND_FEE_CENTS = {"screening": 2_500, "full": 6_000, "paediatric": 4_500}


def appointment_minutes(kind: str) -> int:
    """Exact minutes an appointment kind books the booth for."""
    if kind not in KIND_MINUTES:
        raise ValidationError(f"kind must be one of {', '.join(APPOINTMENT_KINDS)}: {kind!r}")
    return KIND_MINUTES[kind]


def hearing_fee_cents(kind: str, concession: bool) -> int:
    """Fee for an appointment kind; a concession halves it exactly."""
    appointment_minutes(kind)
    fee = KIND_FEE_CENTS[kind]
    return fee // 2 if concession else fee


def pta_tenths(thresholds_db: list[int]) -> int:
    """Pure-tone average in tenths of a decibel, exact integer math."""
    if not thresholds_db:
        raise ValidationError("thresholds_db must not be empty")
    if any(value < -10 or value > 120 for value in thresholds_db):
        raise ValidationError("thresholds_db must sit -10..120")
    return sum(thresholds_db) * 10 // len(thresholds_db)


def hearing_grade(pta_db_tenths: int) -> str:
    """Loss grade from a pure-tone average in tenths of a decibel."""
    if pta_db_tenths < 200:
        return "normal"
    if pta_db_tenths < 350:
        return "mild"
    if pta_db_tenths < 500:
        return "moderate"
    if pta_db_tenths < 700:
        return "severe"
    return "profound"


def referral_reason(left_pta_tenths: int, right_pta_tenths: int) -> str | None:
    """Why an audiogram refers onward, or None when it does not."""
    if abs(left_pta_tenths - right_pta_tenths) >= ASYMMETRY_LIMIT_DB_TENTHS:
        return "asymmetry"
    if max(left_pta_tenths, right_pta_tenths) >= SEVERE_PTA_DB_TENTHS:
        return "severe_loss"
    return None


def calibration_due_at(calibrated_at: str) -> str:
    """When an audiometer calibration lapses, exact days after."""
    moment = parse_ts(calibrated_at, "calibrated_at") + timedelta(days=CALIBRATION_VALID_DAYS)
    return format_ts(moment)


def hearing_refund_cents(fee_cents: int, starts_at: str, cancelled_at: str) -> int:
    """Refund ladder: full at three days, half at one day."""
    return notice_refund_cents(fee_cents, starts_at, cancelled_at, ((72, 10_000), (24, 5_000)))


def _booth(store: Store, booth_id: int) -> Record:
    return store.get("hearing_booths", booth_id)


def _audiometer(store: Store, audiometer_id: int) -> Record:
    return store.get("hearing_audiometers", audiometer_id)


def _check_appointment(store: Store, values: Record) -> None:
    booth = _booth(store, int(values["booth_id"]))
    audiometer = _audiometer(store, int(values["audiometer_id"]))
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "hearing appointment")
    minutes = int((ends - starts).total_seconds()) // 60
    expected = appointment_minutes(str(values["kind"]))
    if minutes != expected:
        raise ValidationError(f"a {values['kind']} appointment runs exactly {expected} minutes")
    fee = hearing_fee_cents(str(values["kind"]), bool(int(values["concession"])))
    if int(values["fee_cents"]) != fee:
        raise ValidationError(f"fee_cents must be the computed {fee}")
    if int(values["paid_cents"]) > fee or int(values["refunded_cents"]) > int(values["paid_cents"]):
        raise ValidationError("paid and refunded cents must sit inside the fee")
    if ends > parse_ts(calibration_due_at(str(audiometer["calibrated_at"]))):
        raise ConflictError(f"audiometer {audiometer['code']!r} calibration lapses first")
    if not creating(values):
        return
    if booth["status"] != "in_service":
        raise ConflictError(f"booth {booth['code']!r} is {booth['status']}")
    if audiometer["status"] != "available":
        raise ConflictError(f"audiometer {audiometer['code']!r} is {audiometer['status']}")
    for field, label in (("booth_id", "booth"), ("audiometer_id", "audiometer")):
        clash = store.overlapping(
            "hearing_appointments",
            starts,
            ends,
            where={field: values[field]},
            skip_statuses=("cancelled", "no_show", "completed"),
        )
        if clash is not None:
            raise ConflictError(f"{label} already hosts appointment #{clash['id']} then")
    rows = store.list_compared(
        "hearing_appointments",
        "ends_at",
        ">",
        format_ts(starts),
        where={"status": ("booked", "checked_in")},
        order="starts_at",
    )
    for row in rows:
        if str(row["patient_email"]).lower() != str(values["patient_email"]).lower():
            continue
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"]))):
            raise ConflictError(f"{values['patient_email']!r} already has an appointment then")


def _check_threshold(store: Store, values: Record) -> None:
    appointment = store.get("hearing_appointments", int(values["appointment_id"]))
    if int(values["frequency_hz"]) not in FREQUENCIES_HZ:
        raise ValidationError(
            f"frequency_hz must be one of {', '.join(str(item) for item in FREQUENCIES_HZ)}"
        )
    tested = parse_ts(str(values["tested_at"]))
    if (
        not parse_ts(str(appointment["starts_at"]))
        <= tested
        <= parse_ts(str(appointment["ends_at"]))
    ):
        raise ValidationError("tested_at sits inside the appointment window")
    if not creating(values):
        return
    if appointment["status"] != "checked_in":
        raise ConflictError(f"appointment is {appointment['status']}; thresholds need check-in")
    twins = store.count(
        "hearing_thresholds",
        {
            "appointment_id": appointment["id"],
            "ear": values["ear"],
            "frequency_hz": values["frequency_hz"],
            "status": "recorded",
        },
    )
    if twins:
        raise ConflictError("that ear and frequency already has a threshold")


def _check_calibration(store: Store, values: Record) -> None:
    _audiometer(store, int(values["audiometer_id"]))
    expected = 1 if abs(int(values["deviation_db_tenths"])) <= DEVIATION_LIMIT_DB_TENTHS else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; deviation limit is "
            f"{DEVIATION_LIMIT_DB_TENTHS} tenths"
        )


BOOTH_SPEC = spec(
    "hearing_booths",
    code=text(max_length=20),
    room_label=text(max_length=60),
    max_ambient_db_tenths=count(minimum=100, maximum=600),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)

AUDIOMETER_SPEC = spec(
    "hearing_audiometers",
    code=text(max_length=20),
    model=text(max_length=60),
    calibrated_at=stamp(),
    status=status("available", ("available", "maintenance", "retired")),
    unique=("code",),
    transitions={
        "available": ("maintenance", "retired"),
        "maintenance": ("available", "retired"),
    },
)

APPOINTMENT_SPEC = spec(
    "hearing_appointments",
    booth_id=ref(),
    audiometer_id=ref(),
    patient_name=text(),
    patient_email=email("patient_email"),
    kind=text(choices=APPOINTMENT_KINDS),
    starts_at=stamp(),
    ends_at=stamp(),
    concession=flag(),
    status=status("booked", APPOINTMENT_STATUSES),
    fee_cents=money(),
    paid_cents=money(default=0),
    refunded_cents=money(default=0),
    transitions={"booked": ("checked_in", "cancelled", "no_show"), "checked_in": ("completed",)},
    validate=_check_appointment,
)

THRESHOLD_SPEC = recorded_spec(
    "hearing_thresholds",
    appointment_id=ref(),
    ear=text(choices=EARS),
    frequency_hz=count(minimum=125, maximum=16_000),
    threshold_db=count(minimum=-10, maximum=120),
    masked=flag(),
    tested_at=stamp(),
    validate=_check_threshold,
)

REFERRAL_SPEC = spec(
    "hearing_referrals",
    appointment_id=ref(),
    referred_at=stamp(),
    reason=text(choices=REFERRAL_REASONS),
    urgency=text(choices=REFERRAL_URGENCIES),
    status=status("open", REFERRAL_STATUSES),
    transitions={"open": ("sent", "closed"), "sent": ("closed",)},
)

CALIBRATION_SPEC = recorded_spec(
    "hearing_calibrations",
    audiometer_id=ref(),
    calibrated_at=stamp(),
    technician_name=text(),
    deviation_db_tenths=count(minimum=-500, maximum=500),
    passed=flag(),
    validate=_check_calibration,
)

SPECS = specs_of(
    BOOTH_SPEC, AUDIOMETER_SPEC, APPOINTMENT_SPEC, THRESHOLD_SPEC, REFERRAL_SPEC, CALIBRATION_SPEC
)

__all__ = (
    "APPOINTMENT_KINDS",
    "APPOINTMENT_SPEC",
    "APPOINTMENT_STATUSES",
    "ASYMMETRY_LIMIT_DB_TENTHS",
    "AUDIOMETER_SPEC",
    "BOOTH_SPEC",
    "CALIBRATION_SPEC",
    "CALIBRATION_VALID_DAYS",
    "DEVIATION_LIMIT_DB_TENTHS",
    "EARS",
    "FREQUENCIES_HZ",
    "KIND_FEE_CENTS",
    "KIND_MINUTES",
    "PTA_FREQUENCIES_HZ",
    "REFERRAL_REASONS",
    "REFERRAL_SPEC",
    "REFERRAL_STATUSES",
    "REFERRAL_URGENCIES",
    "SEVERE_PTA_DB_TENTHS",
    "SPECS",
    "THRESHOLD_SPEC",
    "appointment_minutes",
    "calibration_due_at",
    "hearing_fee_cents",
    "hearing_grade",
    "hearing_refund_cents",
    "pta_tenths",
    "referral_reason",
)
