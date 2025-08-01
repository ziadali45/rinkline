"""Defibrillators and oxygen: readiness checks and consumables.

Rules unique to this slice:
- An AED is ready only when all three clocks are green: pads in
  date, battery in date, and a readiness check inside the last
  thirty-five days that passed. The readiness report derives
  that from the records, so a green sticker cannot outlive the
  pads it was stuck on.
- After any deployment the unit is out of service until pads are
  replaced and a passing check is recorded; deployment records
  the incident reference, never the patient's name.
- Oxygen cylinders meter by pressure in whole bar and are swapped
  below fifty bar; a cylinder past its hydrostatic test date is
  quarantined automatically in the report, whatever its pressure.
- Consumable expiries (pads, batteries, masks) are listed by days
  left so replacements are ordered before, not after, the date.
- Readiness by location is viewer-safe — the public should know
  where a working AED hangs. Deployment history and consumable
  ordering need a manager; checks need an operator.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.aed_services import (
    CHECK_INTERVAL_DAYS,
    CHECK_SPEC,
    CONSUMABLES,
    CYLINDER_SPEC,
    DEPLOYMENT_SPEC,
    OXYGEN_SWAP_BAR,
    SPECS,
    UNIT_SPEC,
    add_cylinder,
    add_unit,
    check,
    consumables,
    deploy,
    list_units,
    oxygen,
    policy,
    readiness,
    restock,
    return_ready,
    summary,
)

__all__ = (
    "CHECK_INTERVAL_DAYS",
    "CHECK_SPEC",
    "COMMANDS",
    "CONSUMABLES",
    "CYLINDER_SPEC",
    "DEPLOYMENT_SPEC",
    "OXYGEN_SWAP_BAR",
    "SPECS",
    "UNIT_SPEC",
    "add_cylinder",
    "add_unit",
    "check",
    "consumables",
    "deploy",
    "list_units",
    "oxygen",
    "policy",
    "readiness",
    "restock",
    "return_ready",
    "summary",
)

COMMANDS = (
    commands.cmd("aed policy", "Readiness clocks and thresholds.", policy),
    commands.cmd("aed unit-add", "Add an AED unit (manager).", add_unit),
    commands.cmd("aed units", "List AED units.", list_units),
    commands.cmd("aed readiness", "Which AEDs are ready and why not.", readiness),
    commands.cmd("aed check", "Record a readiness check.", check),
    commands.cmd("aed deploy", "Record a deployment.", deploy),
    commands.cmd("aed restock", "Replace pads after deployment.", restock),
    commands.cmd("aed return", "Return a unit to ready (manager).", return_ready),
    commands.cmd("aed consumables", "Expiring pads/batteries (manager).", consumables),
    commands.cmd("aed cylinder-add", "Add an oxygen cylinder (manager).", add_cylinder),
    commands.cmd("aed oxygen", "Cylinders needing attention.", oxygen),
    commands.cmd("aed summary", "Check and deployment totals (manager).", summary),
)
