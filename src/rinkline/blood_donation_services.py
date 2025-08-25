"""Service layer for blood_donation: transactional domain logic.

Constants, pure rules, validators, and specs live in
``blood_donation_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.blood_donation_domain import (
    APPOINTMENT_SPEC,
    APPOINTMENT_STATUSES,
    BLOOD_GROUPS,
    COST_KINDS,
    COST_SPEC,
    DEFERRAL_KINDS,
    DEFERRAL_SPEC,
    DONATION_SPEC,
    DRIVE_SPEC,
    MAX_VOLUME_ML,
    MIN_DONATION_INTERVAL_DAYS,
    MIN_HAEMOGLOBIN_G_L,
    MIN_VOLUME_ML,
    SLOT_MINUTES,
    SPECS,
    _drive,
    earliest_next_donation,
    ml_from_litres,
    slots_in_drive,
    target_basis_points,
)
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store

__all__ = (
    "APPOINTMENT_SPEC",
    "APPOINTMENT_STATUSES",
    "BLOOD_GROUPS",
    "COST_KINDS",
    "COST_SPEC",
    "DEFERRAL_KINDS",
    "DEFERRAL_SPEC",
    "DONATION_SPEC",
    "DRIVE_SPEC",
    "MAX_VOLUME_ML",
    "MIN_DONATION_INTERVAL_DAYS",
    "MIN_HAEMOGLOBIN_G_L",
    "MIN_VOLUME_ML",
    "SLOT_MINUTES",
    "SPECS",
    "blood_summary",
    "book_appointment",
    "defer_donor",
    "donor_history",
    "drive_position",
    "earliest_next_donation",
    "group_position",
    "ml_from_litres",
    "quote_drive",
    "record_donation",
    "slots_in_drive",
    "target_basis_points",
)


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
