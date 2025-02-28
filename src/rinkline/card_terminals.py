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

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

LOCATIONS = ("front_desk", "cafe", "proshop", "box_office", "skate_hire")
FIRMWARE_FLOOR = (4, 2, 0)
OFFLINE_CEILING_CENTS = 5000
OFFLINE_MAX_STORED = 50
DEFAULT_FEE_BPS = 145


def parse_firmware(raw: str) -> tuple[int, int, int]:
    """Parse a firmware triple, refusing anything malformed."""
    parts = raw.strip().split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValidationError(f"firmware must be a version triple: {raw!r}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def firmware_current(raw: str) -> bool:
    """True at or above the firmware floor."""
    return parse_firmware(raw) >= FIRMWARE_FLOOR


def acquirer_fee_cents(gross_cents: int, fee_bps: int) -> int:
    """Acquirer fee on a batch, exact cents, rounded half up."""
    if gross_cents < 0 or fee_bps < 0 or fee_bps > 2000:
        raise ValidationError("gross and fee_bps must sit in range")
    return (gross_cents * fee_bps + 5000) // 10_000


def expected_net_cents(gross_cents: int, refunds_cents: int, fee_bps: int) -> int:
    """What should land in the bank from one settlement batch."""
    if refunds_cents < 0 or refunds_cents > gross_cents:
        raise ValidationError("refunds_cents cannot pass gross_cents")
    return gross_cents - refunds_cents - acquirer_fee_cents(gross_cents, fee_bps)


TERMINAL_SPEC = spec(
    "card_terminals",
    serial=text(max_length=30),
    location=text(choices=LOCATIONS),
    firmware=text(max_length=20),
    seal_number=text(max_length=30),
    status=status("in_service", ("in_service", "quarantined", "offline", "retired")),
    unique=("serial",),
    transitions={
        "in_service": ("quarantined", "offline", "retired"),
        "quarantined": ("in_service", "retired"),
        "offline": ("in_service", "quarantined", "retired"),
    },
)

INSPECTION_SPEC = spec(
    "terminal_inspections",
    terminal_id=ref(),
    inspected_at=stamp(),
    seal_seen=text(max_length=30),
    firmware_seen=text(max_length=20),
    passed=count(maximum=1, default=0),
    inspector_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SETTLEMENT_SPEC = spec(
    "terminal_settlements",
    terminal_id=ref(),
    settled_at=stamp(),
    gross_cents=money(),
    refunds_cents=money(default=0),
    fee_bps=count(maximum=2000, default=DEFAULT_FEE_BPS),
    banked_cents=money(),
    reconciled=count(maximum=1, default=0),
    status=status("recorded", ("recorded", "flagged", "void")),
    transitions={"recorded": ("flagged", "void"), "flagged": ("recorded", "void")},
)

OFFLINE_SPEC = spec(
    "terminal_offline_sales",
    terminal_id=ref(),
    sold_at=stamp(),
    amount_cents=money(),
    stored_count=count(minimum=1, maximum=10_000),
    status=status("stored", ("stored", "uploaded", "void")),
    transitions={"stored": ("uploaded", "void")},
)

SPECS = {s.table: s for s in (TERMINAL_SPEC, INSPECTION_SPEC, SETTLEMENT_SPEC, OFFLINE_SPEC)}


# -- service layer ---------------------------------------------------
def register_terminal(
    store: Store, serial: str, location: str, firmware: str, seal_number: str
) -> Record:
    """Register a terminal; stale firmware cannot enter service."""
    if not firmware_current(firmware):
        raise ConflictError(f"firmware {firmware} is below the floor {FIRMWARE_FLOOR}")
    return store.create(
        "card_terminals",
        {
            "serial": serial,
            "location": location,
            "firmware": firmware,
            "seal_number": seal_number,
        },
    )


def inspect_terminal(
    store: Store,
    terminal_id: int,
    inspected_at: str,
    seal_seen: str,
    firmware_seen: str,
    inspector_name: str,
) -> Record:
    """Daily tamper and firmware inspection; failure quarantines."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "retired":
            raise ConflictError(f"terminal {terminal['serial']} is retired")
        passed = seal_seen == terminal["seal_number"] and firmware_current(firmware_seen)
        entry = store.create(
            "terminal_inspections",
            {
                "terminal_id": terminal_id,
                "inspected_at": inspected_at,
                "seal_seen": seal_seen,
                "firmware_seen": firmware_seen,
                "passed": 1 if passed else 0,
                "inspector_name": inspector_name,
            },
        )
        if not passed:
            store.update("card_terminals", terminal_id, {"status": "quarantined"})
        elif terminal["status"] == "quarantined":
            store.update("card_terminals", terminal_id, {"status": "in_service"})
    entry["seal_match"] = seal_seen == terminal["seal_number"]
    entry["firmware_current"] = firmware_current(firmware_seen)
    return entry


def settle_batch(
    store: Store,
    terminal_id: int,
    settled_at: str,
    gross_cents: int,
    refunds_cents: int,
    fee_bps: int,
    banked_cents: int,
) -> Record:
    """Settle a batch; a cent of drift flags it for review."""
    parse_ts(settled_at, "settled_at")
    expected = expected_net_cents(gross_cents, refunds_cents, fee_bps)
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "quarantined":
            raise ConflictError(f"terminal {terminal['serial']} is quarantined")
        entry = store.create(
            "terminal_settlements",
            {
                "terminal_id": terminal_id,
                "settled_at": settled_at,
                "gross_cents": gross_cents,
                "refunds_cents": refunds_cents,
                "fee_bps": fee_bps,
                "banked_cents": banked_cents,
                "reconciled": 1 if banked_cents == expected else 0,
                "status": "recorded" if banked_cents == expected else "flagged",
            },
        )
    entry["expected_net_cents"] = expected
    entry["variance_cents"] = banked_cents - expected
    entry["fee_cents"] = acquirer_fee_cents(gross_cents, fee_bps)
    return entry


def offline_sale(
    store: Store, terminal_id: int, sold_at: str, amount_cents: int, stored_count: int
) -> Record:
    """Store an offline sale inside the stated ceilings."""
    parse_ts(sold_at, "sold_at")
    if amount_cents > OFFLINE_CEILING_CENTS:
        raise ConflictError("offline sale passes the per-transaction ceiling")
    if stored_count > OFFLINE_MAX_STORED:
        raise ConflictError("offline store is full; upload before selling more")
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "quarantined":
            raise ConflictError(f"terminal {terminal['serial']} is quarantined")
        entry = store.create(
            "terminal_offline_sales",
            {
                "terminal_id": terminal_id,
                "sold_at": sold_at,
                "amount_cents": amount_cents,
                "stored_count": stored_count,
            },
        )
        if terminal["status"] == "in_service":
            store.update("card_terminals", terminal_id, {"status": "offline"})
    entry["ceiling_cents"] = OFFLINE_CEILING_CENTS
    return entry


def upload_offline(store: Store, sale_id: int, uploaded_at: str) -> Record:
    """Upload a stored offline sale when the link returns."""
    parse_ts(uploaded_at, "uploaded_at")
    with store.transaction():
        sale = store.get("terminal_offline_sales", sale_id)
        entry = store.transition("terminal_offline_sales", sale_id, "uploaded")
        terminal = store.get("card_terminals", int(sale["terminal_id"]))
        if terminal["status"] == "offline":
            store.update("card_terminals", int(terminal["id"]), {"status": "in_service"})
    return entry


def terminal_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, settlements, and offline risk over a window."""
    return {
        "inspections": store.count_between("terminal_inspections", "inspected_at", start, end),
        "inspection_failures": store.count_between(
            "terminal_inspections", "inspected_at", start, end, {"passed": 0}
        ),
        "settlements": store.count_between("terminal_settlements", "settled_at", start, end),
        "gross_cents": store.sum_between(
            "terminal_settlements", "gross_cents", "settled_at", start, end
        ),
        "banked_cents": store.sum_between(
            "terminal_settlements", "banked_cents", "settled_at", start, end
        ),
        "flagged_batches": store.count("terminal_settlements", {"status": "flagged"}),
        "offline_stored_cents": store.sum_field(
            "terminal_offline_sales", "amount_cents", {"status": "stored"}
        ),
        "terminals_by_location": store.group_counts(
            "card_terminals", "location", choices=LOCATIONS
        ),
    }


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
