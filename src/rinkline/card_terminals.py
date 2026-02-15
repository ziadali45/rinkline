"""Card terminals: tamper checks, settlements, and offline limits.

Rules unique to this slice:
- A payment terminal is a trust boundary. Its serial, firmware,
  and tamper seal are recorded, and a daily inspection compares
  the seal number against the register; a mismatch quarantines
  the terminal in the same transaction, before it takes money.
- Firmware older than the stated floor is refused at inspection:
  unpatched terminals are how card data leaves buildings. The
  floor is a version triple compared numerically, not as text.
- Settlement batches reconcile to the cent: gross, refunds, and
  the acquirer's fee in basis points must net to the amount
  banked, or the batch is flagged rather than filed.
- Offline mode has a stated ceiling in cents per transaction and
  a stated count of stored transactions; past either, the
  terminal stops rather than storing risk it cannot price.
- The catalogue is viewer-safe. Inspections need an operator;
  registering terminals, settlements, and the summary (money)
  need a manager. No card numbers are stored anywhere here.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.card_terminals_domain import (
    DEFAULT_FEE_BPS,
    FIRMWARE_FLOOR,
    INSPECTION_SPEC,
    LOCATIONS,
    OFFLINE_CEILING_CENTS,
    OFFLINE_MAX_STORED,
    OFFLINE_SPEC,
    SETTLEMENT_SPEC,
    SPECS,
    TERMINAL_SPEC,
    acquirer_fee_cents,
    expected_net_cents,
    firmware_current,
    parse_firmware,
)
from rinkline.card_terminals_services import (
    inspect_terminal,
    offline_sale,
    register_terminal,
    settle_batch,
    terminal_summary,
    upload_offline,
)

__all__ = [
    "COMMANDS",
    "DEFAULT_FEE_BPS",
    "FIRMWARE_FLOOR",
    "INSPECTION_SPEC",
    "LOCATIONS",
    "OFFLINE_CEILING_CENTS",
    "OFFLINE_MAX_STORED",
    "OFFLINE_SPEC",
    "SETTLEMENT_SPEC",
    "SPECS",
    "TERMINAL_SPEC",
    "acquirer_fee_cents",
    "expected_net_cents",
    "firmware_current",
    "inspect_terminal",
    "offline_sale",
    "parse_firmware",
    "register_terminal",
    "settle_batch",
    "terminal_summary",
    "upload_offline",
]


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    locations=LOCATIONS,
    firmware_floor=".".join(str(part) for part in FIRMWARE_FLOOR),
    offline_ceiling_cents=OFFLINE_CEILING_CENTS,
    offline_max_stored=OFFLINE_MAX_STORED,
    default_fee_bps=DEFAULT_FEE_BPS,
)
list_terminals = commands.lister("card_terminals", order="serial", filters=("location", "status"))
register = commands.delegate(register_terminal, "serial", "location", "firmware", "seal_number")
inspect = commands.delegate(
    inspect_terminal,
    "terminal_id:int",
    "inspected_at",
    "seal_seen",
    "firmware_seen",
    "inspector_name",
)
settle = commands.delegate(
    settle_batch,
    "terminal_id:int",
    "settled_at",
    "gross_cents:int",
    "refunds_cents:int=0",
    "fee_bps:int=145",
    "banked_cents:int",
)
offline = commands.delegate(
    offline_sale, "terminal_id:int", "sold_at", "amount_cents:int", "stored_count:int"
)
upload = commands.delegate(upload_offline, "id:int", "uploaded_at")
summary = commands.delegate(terminal_summary, "window")

COMMANDS = commands.registry(
    "terminals",
    ("catalogue", "Locations, firmware floor, offline ceilings.", catalogue),
    ("list", "Card terminals (manager).", list_terminals),
    ("register", "Register a terminal (manager).", register),
    ("inspect", "Tamper seal and firmware inspection.", inspect),
    ("settle", "Settle a batch (manager).", settle),
    ("offline-sale", "Store an offline sale.", offline),
    ("upload", "Upload a stored offline sale.", upload),
    ("summary", "Card terminal summary (manager).", summary),
)
