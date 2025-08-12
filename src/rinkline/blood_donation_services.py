"""Service layer for blood_donation: specs, pure rules, domain logic.

Split from ``blood_donation`` so the declarative and transactional
half reads separately from the CLI wiring; ``blood_donation``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

BLOOD_GROUPS = ("O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+")
DEFERRAL_KINDS = ("travel", "medication", "tattoo", "illness", "low_iron", "other")
COST_KINDS = ("venue", "staffing", "consumables", "transport", "other")
SLOT_MINUTES = 30
MIN_DONATION_INTERVAL_DAYS = 84
MIN_HAEMOGLOBIN_G_L = 125
MIN_VOLUME_ML = 405
MAX_VOLUME_ML = 495
APPOINTMENT_STATUSES = ("booked", "arrived", "donated", "deferred", "no_show", "cancelled")


def ml_from_litres(litres: Decimal) -> int:
    """Whole millilitres from a Decimal litre volume, fractions refused."""
    millilitres = litres * 1_000
    if millilitres != millilitres.to_integral_value():
        raise ValidationError(f"volume {litres} litres is not a whole number of millilitres")
    if millilitres <= 0:
        raise ValidationError("volume must be positive")
    return int(millilitres)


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


def book_appointment(
    store: Store,
    drive_id: int,
    donor_name: str,
    donor_email: str,
    slot_at: str,
    blood_group: str,
) -> Record:
    """Book a donor slot; beds, interval, and deferrals are checked."""
    row = store.add(
        "donor_appointments",
        drive_id=drive_id,
        donor_name=donor_name,
        donor_email=donor_email,
        slot_at=slot_at,
        blood_group=blood_group,
    )
    drive = _drive(store, drive_id)
    taken = [
        item
        for item in store.list("donor_appointments", where={"drive_id": drive_id})
        if item["status"] in ("booked", "arrived", "donated")
        and parse_ts(str(item["slot_at"])) == parse_ts(slot_at)
    ]
    row["beds_left_in_slot"] = int(drive["beds"]) - len(taken)
    return row


def record_donation(
    store: Store,
    appointment_id: int,
    donated_at: str,
    volume_ml: int,
    haemoglobin_g_l: int,
) -> Record:
    """Record a unit and move the appointment to donated together."""
    with store.transaction():
        row = store.add(
            "blood_donations",
            appointment_id=appointment_id,
            donated_at=donated_at,
            volume_ml=volume_ml,
            haemoglobin_g_l=haemoglobin_g_l,
        )
        store.transition("donor_appointments", appointment_id, "donated")
    row["next_eligible_at"] = earliest_next_donation(donated_at)
    return row


def defer_donor(
    store: Store,
    appointment_id: int,
    reason_kind: str,
    deferred_until: str,
    recorded_at: str,
) -> Record:
    """Defer an arrived donor and stamp the appointment deferred."""
    appointment = store.get_in("donor_appointments", appointment_id, ("arrived",), "appointment")
    with store.transaction():
        row = store.add(
            "donor_deferrals",
            appointment_id=appointment_id,
            reason_kind=reason_kind,
            deferred_until=deferred_until,
            recorded_at=recorded_at,
        )
        store.transition("donor_appointments", appointment_id, "deferred")
    row["donor_email"] = appointment["donor_email"]
    return row


def drive_position(store: Store, drive_id: int) -> Record:
    """Units, groups, deferrals, and cost per unit for one drive."""
    drive = _drive(store, drive_id)
    appointments = store.list("donor_appointments", where={"drive_id": drive_id})
    appointment_ids = {int(row["id"]) for row in appointments}
    donations = [
        row
        for row in store.list("blood_donations", where={"status": "recorded"})
        if int(row["appointment_id"]) in appointment_ids
    ]
    deferrals = [
        row
        for row in store.list("donor_deferrals", where={"status": "recorded"})
        if int(row["appointment_id"]) in appointment_ids
    ]
    costs = store.list("blood_drive_costs", where={"drive_id": drive_id, "status": "recorded"})
    total_cost = int(drive["hire_cents"]) + commands.total_cents(costs, "amount_cents")
    units = len(donations)
    return {
        "drive_id": drive_id,
        "venue_label": drive["venue_label"],
        "status": drive["status"],
        "places": slots_in_drive(
            str(drive["starts_at"]), str(drive["ends_at"]), int(drive["beds"])
        ),
        "appointments": len(appointments),
        "appointments_by_status": commands.counts_by(appointments, "status", APPOINTMENT_STATUSES),
        "units": units,
        "target_units": drive["target_units"],
        "target_basis_points": target_basis_points(units, int(drive["target_units"])),
        "volume_ml": commands.total_cents(donations, "volume_ml"),
        "deferrals": len(deferrals),
        "total_cost_cents": total_cost,
        "cost_per_unit_cents": total_cost // units if units else None,
    }


def group_position(store: Store, blood_group: str, start: datetime, end: datetime) -> Record:
    """One blood group's appointments and units over a window."""
    if blood_group not in BLOOD_GROUPS:
        raise ValidationError(f"unknown blood group {blood_group!r}")
    appointments = [
        row
        for row in store.between("donor_appointments", "slot_at", start, end)
        if row["blood_group"] == blood_group
    ]
    appointment_ids = {int(row["id"]) for row in appointments}
    donations = [
        row
        for row in store.list("blood_donations", where={"status": "recorded"})
        if int(row["appointment_id"]) in appointment_ids
    ]
    return {
        "blood_group": blood_group,
        "appointments": len(appointments),
        "donated": commands.count_where(appointments, "status", "donated"),
        "deferred": commands.count_where(appointments, "status", "deferred"),
        "no_shows": commands.count_where(appointments, "status", "no_show"),
        "units": len(donations),
        "volume_ml": commands.total_cents(donations, "volume_ml"),
    }


def blood_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Drives, units, deferrals, and costs over a window."""
    drives = store.between("blood_drives", "starts_at", start, end)
    donations = store.between("blood_donations", "donated_at", start, end)
    recorded = [row for row in donations if row["status"] == "recorded"]
    deferrals = store.between("donor_deferrals", "recorded_at", start, end)
    costs = store.between("blood_drive_costs", "incurred_at", start, end)
    return {
        "drives": len(drives),
        "units": len(recorded),
        "volume_ml": commands.total_cents(recorded, "volume_ml"),
        "deferrals": len([row for row in deferrals if row["status"] == "recorded"]),
        "deferrals_by_kind": commands.counts_by(deferrals, "reason_kind", DEFERRAL_KINDS),
        "hire_cents": commands.total_cents(drives, "hire_cents"),
        "cost_cents": commands.total_cents(costs, "amount_cents"),
    }


def quote_drive(starts_at: str, ends_at: str, beds: int, hire_cents: int) -> Record:
    """Places and hire cost per place for a planned drive (viewer)."""
    places = slots_in_drive(starts_at, ends_at, beds)
    if hire_cents < 0:
        raise ValidationError("hire_cents must not be negative")
    return {
        "places": places,
        "beds": beds,
        "hire_cents": hire_cents,
        "hire_per_place_cents": hire_cents // places,
    }


def donor_history(store: Store, donor_email: str) -> list[Record]:
    """One donor's appointments with units and deferrals attached."""
    rows: list[Record] = []
    for appointment in store.list("donor_appointments", order="slot_at"):
        if str(appointment["donor_email"]).lower() != donor_email.lower():
            continue
        units = store.list(
            "blood_donations",
            where={"appointment_id": appointment["id"], "status": "recorded"},
        )
        deferrals = store.list(
            "donor_deferrals",
            where={"appointment_id": appointment["id"], "status": "recorded"},
        )
        rows.append(
            {
                "appointment_id": appointment["id"],
                "slot_at": appointment["slot_at"],
                "blood_group": appointment["blood_group"],
                "status": appointment["status"],
                "volume_ml": commands.total_cents(units, "volume_ml"),
                "deferred_until": deferrals[0]["deferred_until"] if deferrals else None,
            }
        )
    return rows
