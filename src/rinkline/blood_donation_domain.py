"""Domain layer for blood_donation: constants, pure rules, validators, specs.

Split from ``blood_donation_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``blood_donation_services`` re-exports
these names for existing callers, and ``blood_donation`` wires the CLI.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import ml_from_litres as ml_from_litres

BLOOD_GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")
DEFERRAL_KINDS = ("travel", "medication", "tattoo", "illness", "low_iron", "other")
COST_KINDS = ("venue", "staffing", "consumables", "transport", "other")
SLOT_MINUTES = 30
MIN_DONATION_INTERVAL_DAYS = 84
MIN_HAEMOGLOBIN_G_L = 125
MIN_VOLUME_ML = 405
MAX_VOLUME_ML = 495
APPOINTMENT_STATUSES = ("booked", "arrived", "donated", "deferred", "no_show", "cancelled")


def slots_in_drive(starts_at: str, ends_at: str, beds: int) -> int:
    """Donor places in a drive: whole half-hour slots times beds."""
    if beds < 1:
        raise ValidationError("beds must be positive")
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "blood drive")
    minutes = int(minutes_between(starts, ends))
    if minutes % SLOT_MINUTES:
        raise ValidationError(f"a drive runs in whole {SLOT_MINUTES}-minute slots")
    return minutes // SLOT_MINUTES * beds


def earliest_next_donation(last_donated_at: str) -> str:
    """First date a donor may give again, exact interval days later."""
    moment = parse_ts(last_donated_at, "last_donated_at") + timedelta(
        days=MIN_DONATION_INTERVAL_DAYS
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def target_basis_points(units: int, target_units: int) -> int:
    """Progress to target in basis points, capped at the whole."""
    if units < 0 or target_units < 1:
        raise ValidationError("units must not be negative and target must be positive")
    return min(10_000, units * 10_000 // target_units)


def _drive(store: Store, drive_id: int) -> Record:
    return store.get("blood_drives", drive_id)


def _check_drive(_store: Store, values: Record) -> None:
    slots = slots_in_drive(str(values["starts_at"]), str(values["ends_at"]), int(values["beds"]))
    if int(values["target_units"]) > slots:
        raise ValidationError(
            f"target {values['target_units']} units exceeds the {slots} donor places"
        )


def _donor_last_donation(store: Store, donor_email: str) -> datetime | None:
    appointment_ids = {
        int(row["id"])
        for row in store.list("donor_appointments")
        if str(row["donor_email"]).lower() == donor_email.lower()
    }
    moments = [
        parse_ts(str(row["donated_at"]))
        for row in store.list("blood_donations", where={"status": "recorded"})
        if int(row["appointment_id"]) in appointment_ids
    ]
    return max(moments) if moments else None


def _check_appointment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    drive = _drive(store, int(values["drive_id"]))
    if drive["status"] not in ("scheduled", "open"):
        raise ConflictError(f"drive at {drive['venue_label']!r} is {drive['status']}")
    slot = parse_ts(str(values["slot_at"]), "slot_at")
    if not parse_ts(str(drive["starts_at"])) <= slot < parse_ts(str(drive["ends_at"])):
        raise ValidationError("slot_at must sit inside the drive window")
    offset = int(minutes_between(parse_ts(str(drive["starts_at"])), slot))
    if offset % SLOT_MINUTES:
        raise ValidationError(f"slots start every {SLOT_MINUTES} minutes from the drive start")
    same_slot = [
        row
        for row in store.list("donor_appointments", where={"drive_id": drive["id"]})
        if row["status"] in ("booked", "arrived", "donated")
        and parse_ts(str(row["slot_at"])) == slot
    ]
    if len(same_slot) + 1 > int(drive["beds"]):
        raise ConflictError(f"the {values['slot_at']} slot already fills all {drive['beds']} beds")
    for row in store.list("donor_appointments", where={"drive_id": drive["id"]}):
        if str(row["donor_email"]).lower() == str(values["donor_email"]).lower() and row[
            "status"
        ] in ("booked", "arrived"):
            raise ConflictError(f"{values['donor_email']} already has an appointment at this drive")
    last = _donor_last_donation(store, str(values["donor_email"]))
    if last is not None and slot < last + timedelta(days=MIN_DONATION_INTERVAL_DAYS):
        raise ConflictError(
            f"donor last gave {last.strftime('%Y-%m-%dT%H:%M:%SZ')}; "
            f"{MIN_DONATION_INTERVAL_DAYS} days must pass before giving again"
        )
    for deferral in store.list("donor_deferrals", where={"status": "recorded"}):
        appointment = store.get("donor_appointments", int(deferral["appointment_id"]))
        if str(appointment["donor_email"]).lower() != str(values["donor_email"]).lower():
            continue
        if slot < parse_ts(str(deferral["deferred_until"])):
            raise ConflictError(
                f"donor is deferred for {deferral['reason_kind']} until "
                f"{deferral['deferred_until']}"
            )


def _check_donation(store: Store, values: Record) -> None:
    if int(values["haemoglobin_g_l"]) < MIN_HAEMOGLOBIN_G_L:
        raise ValidationError(
            f"haemoglobin {values['haemoglobin_g_l']} g/l is under the "
            f"{MIN_HAEMOGLOBIN_G_L} g/l floor; defer the donor instead"
        )
    if not MIN_VOLUME_ML <= int(values["volume_ml"]) <= MAX_VOLUME_ML:
        raise ValidationError(
            f"volume_ml must sit {MIN_VOLUME_ML}-{MAX_VOLUME_ML} for a whole-blood unit"
        )
    if creating(values):
        appointment = store.get("donor_appointments", int(values["appointment_id"]))
        if appointment["status"] not in ("arrived", "donated"):
            raise ConflictError(
                f"appointment is {appointment['status']}; the donor must arrive first"
            )
        existing = store.list(
            "blood_donations", where={"appointment_id": appointment["id"], "status": "recorded"}
        )
        if existing:
            raise ConflictError("this appointment already recorded a donation")


def _check_deferral(store: Store, values: Record) -> None:
    if parse_ts(str(values["deferred_until"])) <= parse_ts(str(values["recorded_at"])):
        raise ValidationError("deferred_until must sit after the deferral is recorded")
    if creating(values):
        appointment = store.get("donor_appointments", int(values["appointment_id"]))
        if appointment["status"] == "donated":
            raise ConflictError("a donor who gave today cannot also be deferred today")


DRIVE_SPEC = spec(
    "blood_drives",
    venue_label=text(max_length=80),
    organiser_email=email("organiser_email"),
    starts_at=stamp(),
    ends_at=stamp(),
    beds=count(minimum=1, maximum=40),
    target_units=count(minimum=1, maximum=2_000),
    hire_cents=money(),
    status=status("scheduled", ("scheduled", "open", "closed", "cancelled")),
    transitions={
        "scheduled": ("open", "cancelled"),
        "open": ("closed", "cancelled"),
    },
    validate=_check_drive,
)

APPOINTMENT_SPEC = spec(
    "donor_appointments",
    drive_id=ref(),
    donor_name=text(max_length=80),
    donor_email=email("donor_email"),
    slot_at=stamp(),
    blood_group=text(choices=BLOOD_GROUPS),
    status=status("booked", APPOINTMENT_STATUSES),
    transitions={
        "booked": ("arrived", "no_show", "cancelled"),
        "arrived": ("donated", "deferred"),
    },
    validate=_check_appointment,
)

DONATION_SPEC = recorded_spec(
    "blood_donations",
    appointment_id=ref(),
    donated_at=stamp(),
    volume_ml=count(minimum=1, maximum=2_000),
    haemoglobin_g_l=count(minimum=1, maximum=300),
    validate=_check_donation,
)

DEFERRAL_SPEC = recorded_spec(
    "donor_deferrals",
    appointment_id=ref(),
    reason_kind=text(choices=DEFERRAL_KINDS),
    deferred_until=stamp(),
    recorded_at=stamp(),
    validate=_check_deferral,
)

COST_SPEC = recorded_spec(
    "blood_drive_costs",
    drive_id=ref(),
    kind=text(choices=COST_KINDS),
    amount_cents=money(),
    incurred_at=stamp(),
)

SPECS = specs_of(DRIVE_SPEC, APPOINTMENT_SPEC, DONATION_SPEC, DEFERRAL_SPEC, COST_SPEC)
