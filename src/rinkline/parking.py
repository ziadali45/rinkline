"""Parking permits and stays: zones, grace, caps, and EV discipline.

Rules unique to this slice:
- Four zones price differently per started hour: accessible 50
  cents, standard 150, premium 300, EV 200. The first 15 minutes
  are free grace; after that each started hour bills in full, and
  a stay never bills more than ten hours however long it runs.
- EV bays are for charging, not storage: a stay past four hours in
  the EV zone adds a flat 1,000-cent overstay charge on top of the
  hourly charge, so the cap cannot make hogging a charger cheap.
- Permits price by whole days with commitment tiers: under 30 days
  full daily rate, 30-89 days 20% off, 90+ days 35% off, exact to
  the cent. Daily rate is eight hourly units of the zone.
- A stay covered by a paid-up active permit for the same plate and
  zone, covering both entry and exit, charges zero and records the
  permit it used. A permit that expires mid-stay does not cover
  the stay; the hourly charge applies in full.
- One plate cannot be parked twice at once, and cannot hold two
  overlapping active permits in the same zone.
- Plates and holder emails are personal data: permit and stay
  reads need an operator, the permit register and revenue summary
  need a manager, and only counts and quotes are viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.parking_services import (
    EV_FREE_HOURS,
    EV_OVERSTAY_CENTS,
    GRACE_MINUTES,
    HOURLY_CENTS,
    MAX_BILLED_HOURS,
    MAX_PERMIT_DAYS,
    PERMIT_DAY_HOURS,
    PERMIT_SPEC,
    PLATE_PATTERN,
    SPECS,
    STAY_SPEC,
    ZONE_SPACES,
    ZONES,
    add_permit,
    cancel_permit,
    enter,
    exit_stay,
    list_permits,
    list_stays,
    normalise_plate,
    occupancy,
    pay_permit,
    permit_price_cents,
    quote,
    stay_charge_cents,
    summary,
)

__all__ = (
    "COMMANDS",
    "EV_FREE_HOURS",
    "EV_OVERSTAY_CENTS",
    "GRACE_MINUTES",
    "HOURLY_CENTS",
    "MAX_BILLED_HOURS",
    "MAX_PERMIT_DAYS",
    "PERMIT_DAY_HOURS",
    "PERMIT_SPEC",
    "PLATE_PATTERN",
    "SPECS",
    "STAY_SPEC",
    "ZONES",
    "ZONE_SPACES",
    "add_permit",
    "cancel_permit",
    "enter",
    "exit_stay",
    "list_permits",
    "list_stays",
    "normalise_plate",
    "occupancy",
    "pay_permit",
    "permit_price_cents",
    "quote",
    "stay_charge_cents",
    "summary",
)

COMMANDS = (
    commands.cmd("parking quote", "Stay charge with grace, cap, EV overstay.", quote),
    commands.cmd("parking permit", "Issue a priced parking permit.", add_permit),
    commands.cmd("parking permits", "List permits (holders, manager).", list_permits),
    commands.cmd("parking permit-pay", "Pay toward a permit.", pay_permit),
    commands.cmd("parking permit-cancel", "Cancel; unused share refunded.", cancel_permit),
    commands.cmd("parking enter", "Record a vehicle entering.", enter),
    commands.cmd("parking exit", "Exit and charge, or permit-cover.", exit_stay),
    commands.cmd("parking stays", "List stays (plates, operator).", list_stays),
    commands.cmd("parking occupancy", "Parked counts per zone, no plates.", occupancy),
    commands.cmd("parking summary", "Parking revenue over a window (manager).", summary),
)
