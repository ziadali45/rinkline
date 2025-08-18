"""Laser shows: projector safety, tickets, and effects.

Rules unique to this slice:
- Exclusion distance steps up with projector power in exact
  bands, and a safety check stores the computed verdict for
  the distance actually measured, not the checker's hope.
- A show confirms only with calibration still valid on the
  show date and a passing safety check on file; either one
  missing keeps it scheduled, however many tickets sold.
- One projector plays one show at a time, seats sell against
  capacity in the creating transaction, and group seats take
  a basis-point discount computed in exact cents.
- Pyro loads only for a confirmed show, effects are weighed
  in whole grams, and a venue cancellation refunds every
  live ticket in full whatever the notice.
- Buyer names and ticket money are sensitive: registers,
  positions, and the summary need a manager. Check-in and
  safety checks are operator work; the catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.laser_show_services import (
    CALIBRATION_VALID_DAYS,
    EFFECT_KINDS,
    EFFECT_SPEC,
    GROUP_DISCOUNT_BASIS_POINTS,
    GROUP_DISCOUNT_SEATS,
    LASER_CLASSES,
    MAX_SHOW_MINUTES,
    MIN_SHOW_MINUTES,
    PROJECTOR_SPEC,
    SAFETY_SPEC,
    SHOW_SPEC,
    SHOW_STATUSES,
    SPECS,
    TICKET_SPEC,
    book_tickets,
    buyer_history,
    calibration_due_list,
    calibration_valid_until,
    cancel_show,
    cancel_ticket,
    confirm_show,
    exclusion_metres,
    laser_summary,
    quote_tickets,
    record_safety_check,
    refund_cents,
    show_position,
    ticket_total_cents,
)

__all__ = (
    "CALIBRATION_VALID_DAYS",
    "COMMANDS",
    "EFFECT_KINDS",
    "EFFECT_SPEC",
    "GROUP_DISCOUNT_BASIS_POINTS",
    "GROUP_DISCOUNT_SEATS",
    "LASER_CLASSES",
    "MAX_SHOW_MINUTES",
    "MIN_SHOW_MINUTES",
    "PROJECTOR_SPEC",
    "SAFETY_SPEC",
    "SHOW_SPEC",
    "SHOW_STATUSES",
    "SPECS",
    "TICKET_SPEC",
    "book",
    "book_tickets",
    "buyer_history",
    "calibration_due",
    "calibration_due_list",
    "calibration_valid_until",
    "cancel_show",
    "cancel_ticket",
    "catalogue",
    "check_in",
    "confirm",
    "confirm_show",
    "effect_add",
    "exclusion_metres",
    "laser_summary",
    "position",
    "projector_add",
    "projectors",
    "quote",
    "quote_tickets",
    "record_safety_check",
    "refund_cents",
    "safety_check",
    "show_add",
    "show_cancel",
    "show_complete",
    "show_position",
    "shows",
    "summary",
    "ticket_cancel",
    "ticket_total_cents",
    "tickets",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    laser_classes=LASER_CLASSES,
    effect_kinds=EFFECT_KINDS,
    calibration_valid_days=CALIBRATION_VALID_DAYS,
    group_discount_seats=GROUP_DISCOUNT_SEATS,
)
quote = commands.calculator(quote_tickets, "ticket_cents:int", "seats:int", "power_milliwatts:int")
projectors = commands.lister("laser_projectors", order="label", filters=("laser_class", "status"))
projector_add = commands.creator(
    "laser_projectors", ("label", "laser_class", "power_milliwatts", "last_calibrated_at")
)
shows = commands.lister("laser_shows", order="starts_at", filters=("status",))
show_add = commands.creator(
    "laser_shows",
    ("projector_id", "title", "venue_label", "starts_at", "ends_at", "ticket_cents", "capacity"),
)
book = commands.delegate(
    book_tickets, "show_id:int", "buyer_name", "buyer_email", "seats:int", "booked_at:datestr"
)
tickets = commands.lister(
    "laser_tickets", order="booked_at", filters=("status",), int_filters=("show_id",)
)
check_in = commands.transitioner("laser_tickets", "checked_in")
safety_check = commands.delegate(
    record_safety_check,
    "show_id:int",
    "checked_at:datestr",
    "checker_name",
    "exclusion_metres:int",
)
confirm = commands.delegate(confirm_show, "id:int", "confirmed_at:datestr")
show_complete = commands.transitioner("laser_shows", "completed")
ticket_cancel = commands.delegate(cancel_ticket, "id:int", "cancelled_at:datestr", "by_venue:flag")
show_cancel = commands.delegate(cancel_show, "id:int", "cancelled_at:datestr")
effect_add = commands.creator(
    "laser_effects", ("show_id", "kind", "quantity_grams", "cost_cents", "used_at")
)
calibration_due = commands.delegate(calibration_due_list, "at:date")
position = commands.delegate(show_position, "show_id:int")
summary = commands.delegate(laser_summary, "window")

COMMANDS = commands.registry(
    "lasershow",
    ("catalogue", "Laser classes, effects, calibration.", catalogue),
    ("quote", "Ticket money and exclusion distance.", quote),
    ("projectors", "Projector register (manager).", projectors),
    ("projector-add", "Add a laser projector (manager).", projector_add),
    ("shows", "Show register (manager).", shows),
    ("show-add", "Schedule a laser show (manager).", show_add),
    ("book", "Sell seats (manager).", book),
    ("tickets", "Ticket register (manager).", tickets),
    ("check-in", "Check a ticket in.", check_in),
    ("safety-check", "Record an exclusion measurement.", safety_check),
    ("confirm", "Confirm calibration and safety (manager).", confirm),
    ("show-complete", "Complete a confirmed show.", show_complete),
    ("ticket-cancel", "Cancel on the refund ladder (manager).", ticket_cancel),
    ("show-cancel", "Venue-cancel with full refunds (manager).", show_cancel),
    ("effect-add", "Record a weighed effect (manager).", effect_add),
    ("calibration-due", "Projectors past calibration (manager).", calibration_due),
    ("position", "One show's seats and money (manager).", position),
    ("summary", "Laser summary over a window (manager).", summary),
)
