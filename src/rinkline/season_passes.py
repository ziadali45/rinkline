"""Season passes: prepaid entry without a turnstile loophole.

Rules unique to this slice:
- A product is a dated window with an exact entry cap. Selling a
  pass after the product window has started pro-rates the price by
  whole remaining days, in integer cents, rounded down in the
  buyer's favour; selling after the window ends is refused.
- Entry is a scan, not a claim. A scan inside the window on an
  active pass with entries left is admitted and consumes exactly
  one entry; every other scan is recorded as denied with its
  reason, so the gate log shows refusals as well as admissions.
- One holder may not be sold two live passes for the same product:
  a second active or frozen pass for the same email is a conflict,
  not a quiet duplicate the desk has to untangle later.
- Freezing pauses the clock. Unfreezing extends expiry by the
  whole frozen days, capped at thirty days per freeze, so a pass
  cannot be banked across seasons by freezing it indefinitely.
- Product definitions and prices are viewer-safe. Selling and
  scanning need an operator; the holder register, freezes, expiry
  sweeps, and revenue summary need a manager because they read
  names and move value.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.season_passes_services import (
    DENIALS,
    GATES,
    MAX_FREEZE_DAYS,
    PASS_KINDS,
    PASS_SPEC,
    PRODUCT_SPEC,
    SCAN_SPEC,
    SPECS,
    add_product,
    catalogue,
    expire,
    freeze,
    frozen_extension_days,
    list_passes,
    list_products,
    list_scans,
    prorated_price_cents,
    quote,
    scan,
    sell,
    summary,
    unfreeze,
)

__all__ = (
    "COMMANDS",
    "DENIALS",
    "GATES",
    "MAX_FREEZE_DAYS",
    "PASS_KINDS",
    "PASS_SPEC",
    "PRODUCT_SPEC",
    "SCAN_SPEC",
    "SPECS",
    "add_product",
    "catalogue",
    "expire",
    "freeze",
    "frozen_extension_days",
    "list_passes",
    "list_products",
    "list_scans",
    "prorated_price_cents",
    "quote",
    "scan",
    "sell",
    "summary",
    "unfreeze",
)

COMMANDS = (
    commands.cmd("season-passes catalogue", "Pass kinds and freeze rules.", catalogue),
    commands.cmd("season-passes product-add", "Add a pass product (manager).", add_product),
    commands.cmd("season-passes products", "List pass products.", list_products),
    commands.cmd("season-passes quote", "Pro-rated price at a date.", quote),
    commands.cmd("season-passes sell", "Sell one season pass.", sell),
    commands.cmd("season-passes scan", "Record a gate scan.", scan),
    commands.cmd("season-passes list", "List passes with holders (manager).", list_passes),
    commands.cmd("season-passes scans", "List gate scans (manager).", list_scans),
    commands.cmd("season-passes freeze", "Freeze a pass (manager).", freeze),
    commands.cmd("season-passes unfreeze", "Unfreeze and extend (manager).", unfreeze),
    commands.cmd("season-passes expire", "Expire ended passes (manager).", expire),
    commands.cmd("season-passes summary", "Sales and scan summary (manager).", summary),
)
