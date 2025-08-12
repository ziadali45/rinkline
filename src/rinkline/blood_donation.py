"""Blood donation drives hosted in the rink hall.

Rules unique to this slice:
- A drive is whole half-hour slots times beds, and its unit
  target may not exceed the donor places that arithmetic
  allows; optimism is refused at creation, not discovered
  when the beds run out.
- A slot holds at most one donor per bed, counted across
  live appointments in the creating transaction, and one
  donor holds one appointment per drive.
- A donor who gave inside the last eighty-four days, or who
  sits inside a recorded deferral, cannot book; the interval
  and the deferral are read from the donor's own history by
  email, not from what the booking form claims.
- A unit records only for an arrived donor, once, with
  haemoglobin at or over the floor and a whole-blood volume;
  under the floor the donor is deferred, not bled.
- Donor names, groups, and deferral reasons are sensitive:
  registers, positions, and the summary need a manager.
  Arriving and recording a unit are operator work; the
  catalogue and drive quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.blood_donation_services import (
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
    blood_summary,
    book_appointment,
    defer_donor,
    donor_history,
    drive_position,
    earliest_next_donation,
    group_position,
    ml_from_litres,
    quote_drive,
    record_donation,
    slots_in_drive,
    target_basis_points,
)

__all__ = (
    "APPOINTMENT_SPEC",
    "APPOINTMENT_STATUSES",
    "BLOOD_GROUPS",
    "COMMANDS",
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
    "appointments",
    "arrive",
    "blood_summary",
    "book",
    "book_appointment",
    "catalogue",
    "close_drive",
    "cost_add",
    "defer",
    "defer_donor",
    "donate",
    "donor_history",
    "drive_add",
    "drive_position",
    "drives",
    "earliest_next_donation",
    "group_position",
    "group_report",
    "ml_from_litres",
    "open_drive",
    "position",
    "quote",
    "quote_drive",
    "record_donation",
    "slots_in_drive",
    "summary",
    "target_basis_points",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    blood_groups=BLOOD_GROUPS,
    deferral_kinds=DEFERRAL_KINDS,
    slot_minutes=SLOT_MINUTES,
    min_interval_days=MIN_DONATION_INTERVAL_DAYS,
    min_haemoglobin_g_l=MIN_HAEMOGLOBIN_G_L,
)
quote = commands.calculator(
    quote_drive, "starts_at:datestr", "ends_at:datestr", "beds:int", "hire_cents:int"
)
drives = commands.lister("blood_drives", order="starts_at", filters=("status",))
drive_add = commands.creator(
    "blood_drives",
    (
        "venue_label",
        "organiser_email",
        "starts_at",
        "ends_at",
        "beds",
        "target_units",
        "hire_cents",
    ),
)
open_drive = commands.transitioner("blood_drives", "open")
close_drive = commands.transitioner("blood_drives", "closed")
book = commands.delegate(
    book_appointment, "drive_id:int", "donor_name", "donor_email", "slot_at:datestr", "blood_group"
)
appointments = commands.lister(
    "donor_appointments",
    order="slot_at",
    filters=("status", "blood_group"),
    int_filters=("drive_id",),
)
arrive = commands.transitioner("donor_appointments", "arrived")
donate = commands.delegate(
    record_donation,
    "appointment_id:int",
    "donated_at:datestr",
    "volume_ml:int",
    "haemoglobin_g_l:int",
)
defer = commands.delegate(
    defer_donor,
    "appointment_id:int",
    "reason_kind",
    "deferred_until:datestr",
    "recorded_at:datestr",
)
cost_add = commands.creator(
    "blood_drive_costs", ("drive_id", "kind", "amount_cents", "incurred_at")
)
position = commands.delegate(drive_position, "drive_id:int")
group_report = commands.delegate(group_position, "blood_group", "window")
summary = commands.delegate(blood_summary, "window")

COMMANDS = commands.registry(
    "blooddrive",
    ("catalogue", "Groups, slot length, interval, floors.", catalogue),
    ("quote", "Places and hire per place for a drive.", quote),
    ("drives", "Drive register (manager).", drives),
    ("drive-add", "Plan a drive (manager).", drive_add),
    ("drive-open", "Open a scheduled drive.", open_drive),
    ("drive-close", "Close an open drive (manager).", close_drive),
    ("book", "Book a donor slot (manager).", book),
    ("appointments", "Appointment register (manager).", appointments),
    ("arrive", "Mark a donor arrived.", arrive),
    ("donate", "Record a donated unit.", donate),
    ("defer", "Defer an arrived donor (manager).", defer),
    ("cost-add", "Record a drive cost (manager).", cost_add),
    ("position", "One drive's units and costs (manager).", position),
    ("group-position", "One blood group over a window (manager).", group_report),
    ("summary", "Blood drive summary over a window (manager).", summary),
)
